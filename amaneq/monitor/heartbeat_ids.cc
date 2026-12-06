// Extract one HBF record number per HeartbeatFrame using the pinned format library.
// Never connect to a DAQ channel; input is an explicitly selected FileSink file.
#include <atomic>
#include <csignal>
#include <cstdint>
#include <iostream>
#include <string>
#include <vector>
#include "format/FileReader.hh"
#include "format/Frames.hh"
#include "format/TdcWord.hh"

std::atomic<bool> stopped{false};
void Stop(int) { stopped.store(true); }
int main(int argc, char** argv) {
  if (argc < 2 || argc > 3 || (argc == 3 && std::string(argv[2]) != "--follow")) {
    std::cerr << "usage: amq-heartbeat-ids <unfiltered-file> [--follow]\n";
    return 2;
  }
  std::signal(SIGINT, Stop);
  std::signal(SIGTERM, Stop);
  nda::format::FileReader::Options opts;
  opts.follow = argc == 3;
  nda::format::FileReader reader(opts);
  reader.SetStopFlag(&stopped);
  reader.SetWaitCallback([] { std::cout << "{\"tick\":true}\n" << std::flush; });
  std::string error;
  if (!reader.Open(argv[1], error)) { std::cerr << error << '\n'; return 1; }
  std::vector<std::uint64_t> bytes;
  std::size_t size = 0;
  for (;;) {
    auto status = reader.Next(bytes, size, error);
    if (status == nda::format::FileReader::Status::kEnd) return 0;
    if (status == nda::format::FileReader::Status::kStopped) return 1;
    if (status == nda::format::FileReader::Status::kError) { std::cerr << error << '\n'; return 1; }
    nda::format::TimeFrameView tf;
    if (!nda::format::ParseTimeFrame(reinterpret_cast<const std::uint8_t*>(bytes.data()), size, tf, error)) {
      std::cerr << error << '\n'; return 1;
    }
    for (const auto& stf : tf.subFrames) {
      if (nda::format::KindOfFemType(stf.header->femType) == nda::format::TdcKind::kUnknown) continue;
      std::vector<std::uint32_t> ids;
      std::size_t invalid = 0;
      for (const auto& hbf : stf.frames) {
        bool found = false, ambiguous = false;
        std::uint32_t number = 0;
        for (std::size_t i = 0; i < hbf.nWords; ++i) {
          if (nda::format::HeadOf(hbf.words[i]) != nda::format::kHeartbeat1) continue;
          auto value = nda::format::DecodeHeartbeat1(hbf.words[i]).frameNumber;
          if (found && number != value) ambiguous = true;
          number = value;
          found = true;
        }
        // Multiple identical delimiters inside one stored HBF are one record, not duplicated HBFs.
        if (found && !ambiguous) ids.push_back(number); else ++invalid;
      }
      std::cout << "{\"fem_id\":" << stf.header->femId << ",\"invalid_frames\":" << invalid << ",\"ids\":[";
      for (std::size_t i = 0; i < ids.size(); ++i) std::cout << (i ? "," : "") << ids[i];
      std::cout << "]}\n" << std::flush;
    }
  }
}
