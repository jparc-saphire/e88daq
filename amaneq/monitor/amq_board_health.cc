// Read existing SDS XADC results via the DRP read interface. No DRP data/config writes.
// Usage: amq-board-health ADDRESS base[,up,low] [RBCP_PORT]
#include <cstdio>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>
#include <unistd.h>
#include "FPGAModule.hh"
#include "RegisterMap.hh"
#include "UDPRBCP.hh"

namespace {
class Access {
 public:
  explicit Access(HUL::FPGAModule& module) : module_(module) {}
  void Write(uint32_t address, uint8_t value) {
    if (module_.WriteModule_nByte(address, &value, 1) < 0) throw std::runtime_error("rbcp_write_failed");
  }
  uint32_t Read(uint32_t address, int bytes) {
    uint32_t value = 0;
    // Register byte lanes are spaced by 1<<16, not adjacent RBCP addresses.
    for (int i = 0; i < bytes; ++i) {
      if (module_.ReadModule_nByte(address + (uint32_t(i) << 16), 1) < 0)
        throw std::runtime_error("rbcp_read_failed");
      auto it = module_.GetDataIteratorBegin();
      if (it == module_.GetDataIteratorEnd()) throw std::runtime_error("rbcp_read_length");
      value |= static_cast<uint32_t>(*it & 0xff) << (8 * i);
      if (++it != module_.GetDataIteratorEnd()) throw std::runtime_error("rbcp_read_length");
    }
    return value;
  }

  uint8_t Bridge(uint32_t base, uint8_t command, uint16_t address, uint8_t data = 0) {
    const uint32_t frame = (uint32_t(command) << 24) | (uint32_t(address) << 8) | data;
    for (int i = 0; i < 4; ++i) Write(base + LBUS::SHT_BASE::BBP::kAddrTxd + (uint32_t(i) << 16), frame >> (8 * i));
    Write(base + LBUS::SHT_BASE::BBP::kAddrExec, 0);
    return command == 0x20 ? Read(base + LBUS::SHT_BASE::BBP::kAddrRxd, 1) : 0;
  }
 private:
  HUL::FPGAModule& module_;
};
}
int main(int argc, char** argv) {
  if (argc != 3 && argc != 4) return 2;
  std::vector<std::string> names; std::stringstream list(argv[2]); std::string name;
  while (std::getline(list, name, ',')) {
    if (name != "base" && name != "up" && name != "low") return 2;
    for (const auto& previous : names) if (previous == name) return 2;
    names.push_back(name);
  }
  if (names.empty()) return 2;
  unsigned long port = RBCP::gUdpPort;
  try { if (argc == 4) port = std::stoul(argv[3]); } catch (...) { return 2; }
  if (!port || port > 65535) return 2;
  int output = dup(STDOUT_FILENO); FILE* noise = std::tmpfile();
  if (output < 0 || !noise || dup2(fileno(noise), STDOUT_FILENO) < 0) return 3;
  RBCP::UDPRBCP rbcp(argv[1], port, RBCP::DebugMode::kNoDisp);
  HUL::FPGAModule fpga(rbcp); Access access(fpga); bool failed = false;
  for (const auto& target : names) {
    fflush(stdout); const long before = ftell(noise); std::ostringstream result;
    try {
      const bool base = target == "base";
      const uint32_t bridge = target == "up" ? LBUS::SHT_BASE::BBP::kUpper : LBUS::SHT_BASE::BBP::kLower;
      auto write = [&](uint32_t primary, uint16_t secondary, uint8_t byte) {
        if (base) access.Write(primary, byte); else access.Bridge(bridge, 0x10, secondary, byte);
      };
      auto read = [&](uint32_t primary, uint16_t secondary, int bytes) {
        if (base) return access.Read(primary, bytes);
        uint32_t value = 0;
        for (int i = 0; i < bytes; ++i) value |= uint32_t(access.Bridge(bridge, 0x20, secondary + i)) << (8 * i);
        return value;
      };
      using namespace LBUS;
      write(SDS::kAddrXadcDrpMode, SHT_MZN::SDS::kAddrXadcDrpMode, SDS::kDrpReadMode);
      auto sample = [&](uint8_t address) {
        write(SDS::kAddrXadcDrpAddr, SHT_MZN::SDS::kAddrXadcDrpAddr, address);
        write(SDS::kAddrXadcExecute, SHT_MZN::SDS::kAddrXadcExecute, 1);
        return read(SDS::kAddrXadcDrpDout, SHT_MZN::SDS::kAddrXadcDrpDout, 2);
      };
      const auto raw_temperature = sample(SDS::kAddrDrpTemp);
      uint32_t raw_int = 0, raw_aux = 0;
      if (base) { raw_int = sample(SDS::kAddrDrpVccInt); raw_aux = sample(SDS::kAddrDrpVccAux); }
      const auto status = read(SDS::kAddrSdsStatus, SHT_MZN::SDS::kAddrSdsStatus, 1);
      fflush(stdout); if (ftell(noise) != before) throw std::runtime_error("rbcp_resent");
      result << "{\"fpga\":\"" << target << "\",\"ok\":true,\"raw_temperature\":" << raw_temperature
             << ",\"temperature_celsius\":" << (raw_temperature >> 4) * 503.975 / 4096 - 273.15
             << ",\"status\":" << status << ",\"voltages\":{";
      if (base) result << "\"vccint\":" << 3.0 * (raw_int >> 4) / 4096 << ",\"vccaux\":" << 3.0 * (raw_aux >> 4) / 4096;
      result << "},\"raw_voltages\":{";
      if (base) result << "\"vccint\":" << raw_int << ",\"vccaux\":" << raw_aux;
      result << "}}\n";
    } catch (const std::exception& error) {
      failed = true; result.str(""); result << "{\"fpga\":\"" << target << "\",\"ok\":false,\"error\":\"" << error.what() << "\"}\n";
    }
    const auto text = result.str();
    if (write(output, text.data(), text.size()) != static_cast<ssize_t>(text.size())) return 3;
  }
  close(output); fclose(noise); return failed ? 1 : 0;
}
