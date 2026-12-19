// Scans the time of the SC pairs (and of the T1 edges) around the bases that the B2TT calibration predicts, in the
// whole (prescale) time frames of a b2tt-sc-qa or b2tt-sc-win output, to place the B2TT-SC gate.
//
// The calibration is replayed from the timing file of the output, which holds the records of every input time frame of
// the worker (also of the rejected ones), so the bases are those the worker had online with the chosen calibration. Only
// the time frames whose flags mark the hashed whole-frame sample are read from the data file (they are unbiased); the
// others are skipped with their sizes from the timing file.
//
// Output: PREFIX.records.tsv, one line per predicted record of a sampled time frame:
//   tf  record  base_ns  t1_ns  sc_ns
// t1_ns is t(T1) - base of the nearest T1 leading edge within the search (empty if none); sc_ns is the list of
// t(SC pair) - base within [scan_lo, scan_hi] (comma separated). Records whose scan range leaves the time frame are
// marked with edge=1 in the record column (as "N:edge").
// This file depends on neither ROOT nor FairMQ.
#include <endian.h>
#include <fcntl.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

#include "B2ttScFilter.hh"
#include "Params.hh"
#include "WindowPrune.hh"
#include "e88/B2ttRecord.hh"
#include "format/FileReader.hh"
#include "format/Frames.hh"

namespace {

void Usage() {
  std::cerr << "usage: e88-b2tt-gate-scan --param INDEX --run N [options] DATA TIMING PREFIX\n"
               "  --slope X           E88 ns per E16 tick (default 8.0003242)\n"
               "  --records N         records of the sliding lower edge (default 500)\n"
               "  --drift-blocks N    blocks of the drift fit (default 8; 0: fixed slope)\n"
               "  --jump-ns NS        step that restarts the drift fit (default 2000)\n"
               "  --scan LO,HI        range of t(SC pair) - base written [ns] (default -4000,2000)\n"
               "  --t1-search NS      largest |t(T1) - base| of the nearest T1 [ns] (default 5000)\n"
               "  --all               read every time frame of the data file, not only the sample\n";
}

constexpr double kFrameNs = 65536 * 8.0;

}  // namespace

int main(int argc, char** argv) {
  e88filter::ParamOptions po;
  long run = -1;
  double slope = 8.0003242, jump = 2000, scanLo = -4000, scanHi = 2000, t1Search = 5000;
  int records = 500, blocks = 8;
  bool all = false;
  std::vector<std::string> pos;
  for (int i = 1; i < argc; ++i) {
    const std::string a = argv[i];
    auto value = [&]() -> std::string {
      if (i + 1 >= argc) {
        Usage();
        std::exit(2);
      }
      return argv[++i];
    };
    if (a == "--param") po.index = value();
    else if (a == "--run") run = std::stol(value());
    else if (a == "--slope") slope = std::stod(value());
    else if (a == "--records") records = std::stoi(value());
    else if (a == "--drift-blocks") blocks = std::stoi(value());
    else if (a == "--jump-ns") jump = std::stod(value());
    else if (a == "--t1-search") t1Search = std::stod(value());
    else if (a == "--all") all = true;
    else if (a == "--scan") {
      const auto v = value();
      const auto c = v.find(',');
      if (c == std::string::npos) {
        Usage();
        return 2;
      }
      scanLo = std::stod(v.substr(0, c));
      scanHi = std::stod(v.substr(c + 1));
    } else if (a == "-h" || a == "--help") {
      Usage();
      return 0;
    } else pos.push_back(a);
  }
  if (pos.size() != 3 || po.index.empty() || run < 0 || !(scanLo < scanHi)) {
    Usage();
    return 2;
  }
  std::string error;
  e88filter::Parameters p;
  if (!e88filter::LoadParameters(po, static_cast<std::uint64_t>(run), p, error)) {
    std::cerr << "e88-b2tt-gate-scan: " << error << '\n';
    return 1;
  }
  e88filter::B2ttScConfig c;
  c.slopeNsPerTick = slope;
  c.records = records;
  c.scPairNs = p.settings.Number("sc_pair_window", 0, -1);
  c.tdcLsbNs = p.settings.Number("tdc_lsb_ns", 0, -1);
  c.b2ttDataType = static_cast<int>(p.settings.Integer("b2tt_data_type", 0, -1));
  c.driftBlocks = blocks;
  c.jumpNs = jump;
  e88filter::B2ttScFilter f;
  if (!f.Configure(p.detectors, p.channels, c, error)) {
    std::cerr << "e88-b2tt-gate-scan: " << error << '\n';
    return 1;
  }
  const int t1Plane = p.detectors.Find("TRIG", 0, 0);
  e88filter::WindowPruneConfig wc;
  wc.tdcLsbNs = c.tdcLsbNs;
  wc.b2ttDataType = c.b2ttDataType;
  e88filter::WindowPrune wp;
  if (!wp.Configure(p.detectors, p.channels, wc, error)) {
    std::cerr << "e88-b2tt-gate-scan: " << error << '\n';
    return 1;
  }
  // The data file: the reader finds the end of the FileSink header; the time frames follow back to back.
  nda::format::FileReader reader;
  if (!reader.Open(pos[0], error)) {
    std::cerr << "e88-b2tt-gate-scan: " << error << '\n';
    return 1;
  }
  std::uint64_t offset = reader.Offset();
  const int fd = ::open(pos[0].c_str(), O_RDONLY);
  std::ifstream timing(pos[1], std::ios::binary);
  if (fd < 0 || !timing) {
    std::cerr << "e88-b2tt-gate-scan: cannot open the inputs\n";
    return 1;
  }
  char magic[8];
  std::uint64_t timingRun = 0;
  if (!timing.read(magic, 8) || std::memcmp(magic, "B2TTQA01", 8) || !timing.read(reinterpret_cast<char*>(&timingRun), 8) ||
      le64toh(timingRun) != static_cast<std::uint64_t>(run)) {
    std::cerr << "e88-b2tt-gate-scan: the timing file is not of run " << run << '\n';
    return 1;
  }
  std::ofstream out(pos[2] + ".records.tsv");
  out << "# tf\trecord\tbase_ns\tt1_ns\tsc_ns\n";
  std::vector<std::uint64_t> buf;
  std::vector<double> t1;
  std::uint64_t inputs = 0, read = 0, sampled = 0, recordsAll = 0, predictedAll = 0, written = 0, mismatched = 0;
  std::vector<e88filter::B2ttRecordIn> recs;
  while (timing.peek() != std::char_traits<char>::eof()) {
    std::uint32_t h[4];
    if (!timing.read(reinterpret_cast<char*>(h), sizeof h)) break;
    for (auto& x : h) x = le32toh(x);
    const std::uint32_t tfId = h[0], output = h[2], flags = h[3] & 0xFF, n = h[3] >> 8;
    recs.clear();
    for (std::uint32_t i = 0; i < n; ++i) {
      std::uint64_t w[5];
      if (!timing.read(reinterpret_cast<char*>(w), sizeof w)) {
        std::cerr << "e88-b2tt-gate-scan: truncated timing file\n";
        return 1;
      }
      for (auto& x : w) x = le64toh(x);
      nda::e88::B2ttRecord r;
      if (!nda::e88::DecodeB2ttRecord(w, 5, r)) continue;
      e88filter::B2ttRecordIn in;
      in.frame = r.frameNumber;
      in.count = r.heartbeatCount;
      in.timestamp = r.timestamp;
      in.spill = r.spillId;
      recs.push_back(in);
    }
    ++inputs;
    const auto pr = f.Predict(tfId, recs);
    recordsAll += static_cast<std::uint64_t>(pr.records);
    predictedAll += static_cast<std::uint64_t>(pr.predicted);
    const std::uint64_t at = offset;
    offset += output;
    const bool sample = flags & 1;
    if (output == 0 || (!sample && !all) || pr.predicted == 0) continue;
    if (sample) ++sampled;
    buf.assign((output + 7) / 8, 0);
    if (::pread(fd, buf.data(), output, static_cast<off_t>(at)) != static_cast<ssize_t>(output)) {
      std::cerr << "e88-b2tt-gate-scan: short read at " << at << '\n';
      return 1;
    }
    nda::format::TimeFrameView tf;
    if (!nda::format::ParseTimeFrame(reinterpret_cast<const std::uint8_t*>(buf.data()), output, tf, error) ||
        tf.header->timeFrameId != tfId) {
      ++mismatched;
      continue;
    }
    ++read;
    const auto& sc = f.FormScPairs(tf);
    wp.LeadingTimes(tf, t1Plane, t1);
    int index = 0;
    for (const auto& rt : f.RecordTimes()) {
      ++index;
      if (!rt.predicted) continue;
      ++written;
      const bool edge = rt.baseNs + scanLo < 0 || rt.baseNs + scanHi > kFrameNs;
      out << tfId << '\t' << index << (edge ? ":edge" : "") << (sample ? "" : ":ns") << '\t' << rt.baseNs << '\t';
      double best = 0;
      bool found = false;
      for (double t : t1) {
        const double d = t - rt.baseNs;
        if (std::fabs(d) <= t1Search && (!found || std::fabs(d) < std::fabs(best))) {
          best = d;
          found = true;
        }
      }
      if (found) out << best;
      out << '\t';
      bool first = true;
      for (auto it = std::lower_bound(sc.begin(), sc.end(), rt.baseNs + scanLo); it != sc.end() && *it <= rt.baseNs + scanHi; ++it) {
        out << (first ? "" : ",") << std::lround(*it - rt.baseNs);
        first = false;
      }
      out << '\n';
    }
  }
  ::close(fd);
  std::cerr << "inputs " << inputs << " records " << recordsAll << " predicted " << predictedAll << " sampled " << sampled
            << " read " << read << " mismatched " << mismatched << " written " << written << " drift_ns_per_s "
            << f.Drift() * 1e9 / slope << " jumps " << f.Jumps() << " resets " << f.Resets() << '\n';
  return mismatched ? 1 : 0;
}
