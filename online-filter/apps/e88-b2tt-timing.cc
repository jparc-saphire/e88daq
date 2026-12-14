// Decode the timing stream independently of the filtered data file.
#include <cstdint>
#include <cstring>
#include <endian.h>
#include <fstream>
#include <iostream>
#include <stdexcept>

#include "e88/B2ttRecord.hh"

int main(int argc, char** argv) try {
  if (argc != 2) {
    std::cerr << "usage: e88-b2tt-timing MARKS.timing.bin\n";
    return 2;
  }
  std::ifstream in(argv[1], std::ios::binary);
  if (!in) throw std::runtime_error("cannot open timing file");
  const auto read = [&](auto& field) {
    if (!in.read(reinterpret_cast<char*>(&field), sizeof field)) throw std::runtime_error("truncated timing file");
  };
  char magic[8];
  read(magic);
  if (std::memcmp(magic, "B2TTQA01", 8)) throw std::runtime_error("unknown timing format");
  std::uint64_t run, frames = 0, records = 0, kept = 0;
  read(run);
  run = le64toh(run);
  std::cout << "# run\tindex\ttf\tinput_bytes\toutput_bytes\tflags\tspill\tevent\ttag\ttimestamp\tcount\tframe\thas_id\ttimestamp_valid\n";
  while (in.peek() != std::char_traits<char>::eof()) {
    std::uint32_t h[4];
    read(h);
    for (auto& x : h) x = le32toh(x);
    const auto n = h[3] >> 8;
    if (h[2] > h[1] || (h[3] & 0xc0)) throw std::runtime_error("invalid frame header");
    if (h[2]) ++kept;
    for (std::uint32_t i = 0; i < n; ++i) {
      std::uint64_t words[5];
      read(words);
      for (auto& word : words) word = le64toh(word);
      nda::e88::B2ttRecord r;
      if (!nda::e88::DecodeB2ttRecord(words, 5, r) || r.formatVersion != 2 ||
          r.recordType != nda::e88::B2ttRecord::kTrigger || !r.timeValid)
        throw std::runtime_error("invalid timing record");
      std::cout << run << '\t' << frames << '\t' << h[0] << '\t' << h[1] << '\t' << h[2] << '\t' << (h[3] & 255)
                << '\t' << r.spillId << '\t' << r.eventId << '\t' << r.triggerTag << '\t' << r.timestamp << '\t'
                << r.heartbeatCount << '\t' << r.frameNumber << '\t' << r.hasId << '\t' << r.timestampValid << '\n';
      ++records;
    }
    ++frames;
  }
  if (in.bad() || !std::cout.flush()) throw std::runtime_error("I/O error");
  std::cerr << "run=" << run << " received=" << frames << " kept=" << kept << " b2tt_trigger_records=" << records << '\n';
  return 0;
} catch (const std::exception& e) {
  std::cerr << "e88-b2tt-timing: " << e.what() << '\n';
  return 1;
}
