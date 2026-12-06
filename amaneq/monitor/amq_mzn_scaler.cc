// amq-mzn-scaler: read the free-running scalers of the Str-HRTDC mezzanines of one board, without writing to them.
//
//   amq-mzn-scaler <board-ip> <slot>[,<slot>] [<rbcp-port>]      slot: up | low; port: default 4660
//
// Prints one JSON object per slot on standard output, one per line:
//   {"slot":"up","ok":true,"latch_unix_ns":...,"latch_reply":N,"n":50,"words":[...],"rbcp":R,"seconds":S}
//   {"slot":"low","ok":false,"error":"...","rbcp":R,"seconds":S}
//
// Differences from amaneq-soft's read_mzn_scr:
//   - Nothing is written to the mezzanine registers. read_mzn_scr writes a FIFO reset when the scaler FIFO is not empty;
//     here the slot is reported as not read ("fifo_not_empty"), its FIFO is emptied by reading it, and it is not latched.
//   - Every RBCP transaction is checked. A failed or retransmitted transaction (the RBCP library resends after a 1 s
//     timeout, which may execute a bus-bridge read twice) makes the slot "not read" instead of returning shifted words.
//   - The slots are latched one right after the other before their FIFOs are read, so that the latch times of the two
//     mezzanines of a board differ by a few RBCP transactions only.
//
// The mezzanine registers are reached through the bus bridge of the base FPGA: a command word is written to the
// transmit register (4 RBCP writes), executed (1 RBCP write) and the reply byte read (1 RBCP read). These bus-bridge
// writes go to the base FPGA and do not change any setting.
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

#include <sys/stat.h>
#include <unistd.h>

#include "FPGAModule.hh"
#include "RegisterMap.hh"
#include "UDPRBCP.hh"

namespace {

constexpr uint32_t kComRead = 0x20;   // bus-bridge frame: | 8-bit command | 16-bit address | 8-bit data |
constexpr uint32_t kShiftAddr = 8;
constexpr uint32_t kShiftCom = 24;
constexpr uint32_t kByteOffsetShift = 16;  // byte i of an RBCP register is at address + (i << 16)
constexpr uint32_t kMaxWords = 256;        // bound for the number of scaler words and for emptying a FIFO

using LBUS::SHT_BASE::BBP::kAddrExec;
using LBUS::SHT_BASE::BBP::kAddrRxd;
using LBUS::SHT_BASE::BBP::kAddrTxd;
namespace SCR = LBUS::SHT_MZN::SCR;

struct RbcpError {
  std::string what;
};

// The RBCP library prints "Timeout" on standard output when it resends a packet. Standard output is redirected to a
// temporary file while the board is read; its size tells whether a resend happened.
class ResendWatch {
 public:
  long Size() {
    std::fflush(stdout);
    struct stat st;
    return fstat(STDOUT_FILENO, &st) == 0 ? static_cast<long>(st.st_size) : -1;
  }
};

class Bridge {
 public:
  Bridge(HUL::FPGAModule& fpga, uint32_t base) : fpga_(fpga), base_(base) {}

  uint32_t Read(uint32_t address, int n_byte) {
    uint32_t value = 0;
    for (int i = 0; i < n_byte; ++i) {
      const uint32_t frame = ((address + i) << kShiftAddr) | (kComRead << kShiftCom);
      for (int b = 0; b < 4; ++b) {
        const uint8_t byte = (frame >> (8 * b)) & 0xff;
        Write1(base_ + kAddrTxd + (static_cast<uint32_t>(b) << kByteOffsetShift), byte);
      }
      Write1(base_ + kAddrExec, 0);
      ++rbcp_;
      if (fpga_.ReadModule_nByte(base_ + kAddrRxd, 1) < 0) throw RbcpError{"rbcp_read_failed"};
      auto it = fpga_.GetDataIteratorBegin();
      if (it == fpga_.GetDataIteratorEnd()) throw RbcpError{"rbcp_read_empty"};
      value |= static_cast<uint32_t>(*it & 0xff) << (8 * i);
    }
    return value;
  }
  long Rbcp() const { return rbcp_; }

 private:
  void Write1(uint32_t address, uint8_t byte) {
    ++rbcp_;
    if (fpga_.WriteModule_nByte(address, &byte, 1) < 0) throw RbcpError{"rbcp_write_failed"};
  }
  HUL::FPGAModule& fpga_;
  uint32_t base_;
  long rbcp_ = 0;
};

struct Slot {
  std::string name;
  uint32_t base = 0;
  bool ok = true;
  std::string error;
  uint32_t n = 0;
  uint32_t latch_reply = 0;
  int64_t latch_unix_ns = 0;
  std::vector<uint32_t> words;
  long rbcp = 0;
  double seconds = 0;
};

int64_t UnixNs() {
  return std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::system_clock::now().time_since_epoch()).count();
}

std::string Json(const Slot& s) {
  std::ostringstream o;
  o << "{\"slot\":\"" << s.name << "\",\"ok\":" << (s.ok ? "true" : "false");
  if (s.ok) {
    o << ",\"latch_unix_ns\":" << s.latch_unix_ns << ",\"latch_reply\":" << s.latch_reply << ",\"n\":" << s.n << ",\"words\":[";
    for (size_t i = 0; i < s.words.size(); ++i) o << (i ? "," : "") << s.words[i];
    o << "]";
  } else {
    o << ",\"error\":\"" << s.error << "\"";
  }
  o << ",\"rbcp\":" << s.rbcp << ",\"seconds\":" << s.seconds << "}\n";
  return o.str();
}

void Fail(Slot& s, const std::string& why) {
  if (s.ok) {
    s.ok = false;
    s.error = why;
  }
}

}  // namespace

int main(int argc, char* argv[]) {
  if (argc != 3 && argc != 4) {
    std::cerr << "usage: amq-mzn-scaler <board-ip> <slot>[,<slot>] [<rbcp-port>]   (slot: up | low; reads only)\n";
    return 2;
  }
  const std::string ip = argv[1];
  std::vector<Slot> slots;
  {
    std::stringstream list(argv[2]);
    std::string name;
    while (std::getline(list, name, ',')) {
      Slot s;
      s.name = name;
      if (name == "up") s.base = LBUS::SHT_BASE::BBP::kUpper;
      else if (name == "low") s.base = LBUS::SHT_BASE::BBP::kLower;
      else {
        std::cerr << "#E: slot must be up or low, not " << name << "\n";
        return 2;
      }
      for (const auto& previous : slots) {
        if (previous.name == name) {
          std::cerr << "#E: duplicate slot\n";
          return 2;
        }
      }
      slots.push_back(s);
    }
  }

  if (slots.empty()) return 2;

  // Keep the real standard output for the JSON lines; send the library's own messages to a temporary file.
  const int json_fd = dup(STDOUT_FILENO);
  FILE* noise = std::tmpfile();
  if (json_fd < 0 || !noise || dup2(fileno(noise), STDOUT_FILENO) < 0) {
    std::cerr << "#E: cannot redirect standard output: " << std::strerror(errno) << "\n";
    return 3;
  }
  ResendWatch watch;

  const uint32_t port = argc == 4 ? static_cast<uint32_t>(std::stoul(argv[3])) : RBCP::gUdpPort;
  RBCP::UDPRBCP rbcp(ip, port, RBCP::DebugMode::kNoDisp);
  HUL::FPGAModule fpga(rbcp);

  auto timed = [&](Slot& s, auto&& step) {
    if (!s.ok) return;
    Bridge bridge(fpga, s.base);
    const long before = watch.Size();
    const auto t0 = std::chrono::steady_clock::now();
    try {
      step(bridge);
    } catch (const RbcpError& e) {
      Fail(s, e.what);
    }
    s.seconds += std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    s.rbcp += bridge.Rbcp();
    if (watch.Size() != before) Fail(s, "rbcp_resent");
  };

  // 1. Number of words and an empty FIFO. A FIFO that is not empty is emptied by reading it (no reset is written).
  for (auto& s : slots) {
    timed(s, [&](Bridge& b) {
      s.n = b.Read(SCR::kAddrNumCh, 1);
      if (s.n != 50) throw RbcpError{"bad_word_count"};
      if (!(b.Read(SCR::kAddrStatus, 1) & SCR::kIndexFifoEmpty)) {
        for (uint32_t i = 0; i < kMaxWords && !(b.Read(SCR::kAddrStatus, 1) & SCR::kIndexFifoEmpty); ++i)
          b.Read(SCR::kAddrReadFIFO, 4);
        throw RbcpError{"fifo_not_empty"};
      }
    });
  }
  // 2. Latch (gate 0: counts without gate), one slot right after the other.
  for (auto& s : slots) {
    timed(s, [&](Bridge& b) {
      s.latch_unix_ns = UnixNs();
      s.latch_reply = b.Read(SCR::kAddrLatchCnt, 1);
    });
  }
  // 3. Read the latched words, then check that exactly that many were in the FIFO.
  for (auto& s : slots) {
    timed(s, [&](Bridge& b) {
      s.words.reserve(s.n);
      for (uint32_t i = 0; i < s.n; ++i) s.words.push_back(b.Read(SCR::kAddrReadFIFO, 4));
      if (!(b.Read(SCR::kAddrStatus, 1) & SCR::kIndexFifoEmpty)) throw RbcpError{"fifo_not_empty_after_read"};
    });
  }

  int failed = 0;
  for (auto& s : slots) {
    const std::string line = Json(s);
    if (write(json_fd, line.data(), line.size()) != static_cast<ssize_t>(line.size())) return 3;
    failed += s.ok ? 0 : 1;
  }
  return failed ? 1 : 0;
}
