// File version of the filters: the SC coincidence filter (--kind sc, default of e88-sc-filter), the SC and MRPC coincidence filter (--kind sc-mrpc), the E16 trigger and SC coincidence filter (--kind e16-sc), the trigger filter (--kind trigger) and the plain
// prescale (--kind prescale, default of e88-prescale-filter, built from this file).
//
// SC coincidence filter:
// Reads a file written by the NestDAQ FileSink, keeps the time frames in which one SC counter (SC1 or SC2, one
// segment) has a leading edge on the up and on the down side within the pair window, and always keeps the time
// frames chosen by an unbiased prescale. The output is a FileSink file of the same form (header, kept time
// frames unchanged, trailer), readable by every program that reads the input.
//
// Next to the output, a marks file lists every kept time frame with the reason(s) it was kept, so that the
// prescaled sample can be selected without bias (reason "prescale", whatever the SC decision was).
// A time frame that cannot be parsed is kept (reason "malformed"): the filter never drops what it cannot judge.
#include <sys/stat.h>

#include <cstdlib>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

#include "ScFilterRun.hh"
#include "format/FileReader.hh"

#ifndef E88_FILTER_DEFAULT_KIND
#define E88_FILTER_DEFAULT_KIND "sc"
#endif
#ifndef E88_FILTER_NAME
#define E88_FILTER_NAME "e88-sc-filter"
#endif

namespace {

void Usage() {
  std::cerr <<
      "usage: " E88_FILTER_NAME " --input RUN.dat --output OUT.dat --prescale N [options]\n"
      "  --kind sc|sc-mrpc|sc-mrpc-pairs|e16-sc|b2tt-sc|b2tt-sc-qa|b2tt-sc-win|trigger|prescale\n"
      "                          b2tt-sc-qa: all compatible pairs, hashed whole frames (1/N), timing for every TF\n"
      "                          b2tt-sc-win: the selection of b2tt-sc-qa; the frames kept for B2TT-SC or SC-MRPC keep only\n"
      "                          the edges in windows around the records and the SC-MRPC coincidences (TRIG 0 0 and 0 2 whole)\n"
      "                          b2tt-sc: an SC pair in the gate around the time of an E16 physics trigger predicted from its\n"
      "                          B2TT record; until the calibration is ready, as sc-mrpc-pairs; and prescale\n"
      "                          e16-sc: an SC pair (SC-OR) whose time minus the time of an E16 trigger accept edge (TRIG\n"
      "                          module 0, layer 3) is within the E16-SC window, and prescale\n"
      "                          sc-mrpc-pairs: as sc-mrpc, and in the time frames kept for the coincidence the SC and MRPC hits that\n"
      "                          formed no up/down pair are removed (prescaled time frames are kept whole)\n"
      "                          sc-mrpc: an SC pair and an MRPC pair (up and down of a counter) whose mean times are within the\n"
      "                          SC-MRPC window (SC-OR and MRPC-OR), and prescale\n"
      "                          sc: SC up/down coincidence and prescale; trigger: a leading edge of the E88 trigger\n"
      "                          (TRIG module 0, layer 0) and prescale; prescale: only the prescale, no parameters\n"
      "                          (default " E88_FILTER_DEFAULT_KIND ")\n"
      "  --input FILE            FileSink file to read\n"
      "  --output FILE           filtered FileSink file to write (must not exist)\n"
      "  --prescale N            keep 1/N by position or by hash for b2tt-sc-qa and -win (required, N >= 1)\n"
      "  --prescale-offset K     which of the N (0 <= K < N, default 0)\n"
      "  --param INDEX           e88param index; selects the files by run number\n"
      "  --detector-def FILE     detector definition (overrides the index)\n"
      "  --channel-map FILE      channel map (overrides the index)\n"
      "  --settings FILE         settings (overrides the index)\n"
      "  --allow-unassigned      skip channel-map rows with '-' in fem_ip and ch\n"
      "  --run N                 run number for the index (default: from the FileSink header)\n"
      "  --window NS             max |t(up) - t(down)| (default: sc_pair_window of the settings)\n"
      "  --tdc-lsb-ns X          HR-TDC LSB (default: tdc_lsb_ns of the settings)\n"
      "  --window-b2tt LO,HI     b2tt-sc-win: window around the base of a predicted record [ns]\n"
      "  --window-record LO,HI   b2tt-sc-win: window around a record without a prediction [ns] (default -11000,500)\n"
      "  --window-sc-mrpc LO,HI  b2tt-sc-win: window around the SC pair of an SC-MRPC coincidence [ns] (default -1000,1000)\n"
      "  --window-trailing NS    b2tt-sc-win: trailing edges kept up to NS after a window (default 500)\n"
      "  --mrpc-window NS        sc-mrpc: max |t(up) - t(down)| of an MRPC pair [ns] (default: mrpc_pair_window of the settings)\n"
      "  --sc-mrpc-window LO,HI  sc-mrpc: t(MRPC pair) - t(SC pair) in [LO, HI] ns (default: e88sw_mrpc of the settings)\n"
      "  --e16-sc-window LO,HI   e16-sc: t(SC pair) - t(E16 trigger accept) in [LO, HI] ns (default: e16_sc of the settings)\n"
      "  --b2tt-slope X          b2tt-sc: E88 ns per E16 time stamp tick (default: b2tt_slope of the settings)\n"
      "  --b2tt-records N        b2tt-sc: records of the sliding lower edge (default: b2tt_records of the settings)\n"
      "  --b2tt-sc-gate LO,HI    b2tt-sc: t(SC pair) - predicted base in [LO, HI] ns (default: b2tt_sc of the settings)\n"
      "  --b2tt-reset-gap-s S    b2tt-sc: restart the calibration after a gap between records longer than S s (default 60; 0: never)\n"
      "  --b2tt-reset-per-spill  b2tt-sc: restart the calibration at every spill\n"
      "  --b2tt-trigger-type T   b2tt-sc: trigger type of the physics triggers (default 0)\n"
      "  --b2tt-drift-blocks N   b2tt-sc: blocks of N records whose minima fit the drift of the edge (default 8 for b2tt-sc-qa\n"
      "                          and b2tt-sc-win, 0 otherwise; 0: fixed slope)\n"
      "  --b2tt-jump-ns NS       b2tt-sc: a step of the edge larger than NS restarts the drift fit (default 2000)\n"
      "  --trigger-segments LIST segments of the TRIG plane (module 0, layer 0) for --kind trigger, e.g. 0,1 (default: every mapped segment)\n"
      "  --sc-modules LIST       SC modules to use, e.g. 0,1 (default: every SC plane with two sides)\n"
      "  --marks FILE            marks of the kept time frames (default: OUTPUT.marks.tsv)\n"
      "  --summary FILE          summary as JSON (default: OUTPUT.summary.json)\n"
      "  --max-frames N          stop after N time frames (the output then has no trailer)\n";
}

bool Exists(const std::string& path) {
  struct stat st;
  return ::stat(path.c_str(), &st) == 0;
}

bool ReadBlock(const std::string& path, std::uint64_t offset, std::size_t n, std::vector<char>& out) {
  std::ifstream in(path, std::ios::binary);
  out.assign(n, 0);
  return static_cast<bool>(in.seekg(static_cast<std::streamoff>(offset)).read(out.data(), static_cast<std::streamsize>(n)));
}

}  // namespace

int main(int argc, char** argv) {
  std::string input, output, marksPath, summaryPath;
  e88filter::ScFilterOptions options;
  long long run = -1, maxFrames = -1;
  bool havePrescale = false;
  e88filter::ParseKind(E88_FILTER_DEFAULT_KIND, options.kind);
  for (int i = 1; i < argc; ++i) {
    const std::string a = argv[i];
    auto value = [&]() -> std::string {
      if (i + 1 >= argc) {
        std::cerr << E88_FILTER_NAME ": " << a << " needs a value\n";
        std::exit(2);
      }
      return argv[++i];
    };
    if (a == "--kind") {
      if (!e88filter::ParseKind(value(), options.kind)) {
        std::cerr << E88_FILTER_NAME ": --kind must be sc, sc-mrpc, sc-mrpc-pairs, e16-sc, b2tt-sc, b2tt-sc-qa, b2tt-sc-win, trigger or prescale\n";
        return 2;
      }
    }
    else if (a == "--input") input = value();
    else if (a == "--output") output = value();
    else if (a == "--prescale") { options.prescale = std::stoull(value()); havePrescale = true; }
    else if (a == "--prescale-offset") options.prescaleOffset = std::stoull(value());
    else if (a == "--param") options.param.index = value();
    else if (a == "--detector-def") options.param.detectorDef = value();
    else if (a == "--channel-map") options.param.channelMap = value();
    else if (a == "--settings") options.param.settings = value();
    else if (a == "--allow-unassigned") options.param.allowUnassigned = true;
    else if (a == "--run") run = std::stoll(value());
    else if (a == "--window") options.windowNs = std::stod(value());
    else if (a == "--tdc-lsb-ns") options.tdcLsbNs = std::stod(value());
    else if (a == "--sc-modules") {
      std::stringstream ss(value());
      for (std::string m; std::getline(ss, m, ',');) options.modules.push_back(std::stoi(m));
    }
    else if (a == "--mrpc-window") options.mrpcWindowNs = std::stod(value());
    else if (a == "--sc-mrpc-window") {
      const std::string v = value();
      const auto comma = v.find(',');
      if (comma == std::string::npos) { std::cerr << E88_FILTER_NAME ": --sc-mrpc-window needs LO,HI\n"; return 2; }
      options.scMrpcLoNs = std::stod(v.substr(0, comma));
      options.scMrpcHiNs = std::stod(v.substr(comma + 1));
      options.haveScMrpcWindow = true;
    }
    else if (a == "--e16-sc-window") {
      const std::string v = value();
      const auto comma = v.find(',');
      if (comma == std::string::npos) { std::cerr << E88_FILTER_NAME ": --e16-sc-window needs LO,HI\n"; return 2; }
      options.e16ScLoNs = std::stod(v.substr(0, comma));
      options.e16ScHiNs = std::stod(v.substr(comma + 1));
      options.haveE16ScWindow = true;
    }
    else if (a == "--b2tt-slope") options.b2ttSlope = std::stod(value());
    else if (a == "--b2tt-records") options.b2ttRecords = std::stoi(value());
    else if (a == "--b2tt-sc-gate") {
      const std::string v = value();
      const auto comma = v.find(',');
      if (comma == std::string::npos) { std::cerr << E88_FILTER_NAME ": --b2tt-sc-gate needs LO,HI\n"; return 2; }
      options.b2ttGateLoNs = std::stod(v.substr(0, comma));
      options.b2ttGateHiNs = std::stod(v.substr(comma + 1));
      options.haveB2ttGate = true;
    }
    else if (a == "--window-b2tt" || a == "--window-record" || a == "--window-sc-mrpc") {
      const std::string v = value();
      const auto comma = v.find(',');
      if (comma == std::string::npos) { std::cerr << E88_FILTER_NAME ": " << a << " needs LO,HI\n"; return 2; }
      const double lo = std::stod(v.substr(0, comma)), hi = std::stod(v.substr(comma + 1));
      if (a == "--window-b2tt") { options.winB2ttLoNs = lo; options.winB2ttHiNs = hi; options.haveWinB2tt = true; }
      else if (a == "--window-record") { options.winRecordLoNs = lo; options.winRecordHiNs = hi; options.haveWinRecord = true; }
      else { options.winScMrpcLoNs = lo; options.winScMrpcHiNs = hi; options.haveWinScMrpc = true; }
    }
    else if (a == "--window-trailing") options.winTrailingNs = std::stod(value());
    else if (a == "--b2tt-reset-gap-s") options.b2ttResetGapS = std::stod(value());
    else if (a == "--b2tt-reset-per-spill") options.b2ttResetPerSpill = true;
    else if (a == "--b2tt-trigger-type") options.b2ttTriggerType = std::stoi(value());
    else if (a == "--b2tt-drift-blocks") options.b2ttDriftBlocks = std::stoi(value());
    else if (a == "--b2tt-jump-ns") options.b2ttJumpNs = std::stod(value());
    else if (a == "--trigger-segments") {
      std::stringstream ss(value());
      for (std::string m; std::getline(ss, m, ',');) options.triggerSegments.push_back(std::stoi(m));
    }
    else if (a == "--marks") marksPath = value();
    else if (a == "--summary") summaryPath = value();
    else if (a == "--max-frames") maxFrames = std::stoll(value());
    else if (a == "-h" || a == "--help") { Usage(); return 0; }
    else { std::cerr << E88_FILTER_NAME ": unknown option " << a << "\n"; Usage(); return 2; }
  }
  if (input.empty() || output.empty() || !havePrescale) {
    std::cerr << E88_FILTER_NAME ": --input, --output and --prescale are required\n";
    Usage();
    return 2;
  }
  if (marksPath.empty()) marksPath = output + ".marks.tsv";
  if (summaryPath.empty()) summaryPath = output + ".summary.json";
  if (e88filter::IsB2ttQa(options.kind) &&
      (output == marksPath + ".timing.bin" || summaryPath == marksPath + ".timing.bin")) {
    std::cerr << E88_FILTER_NAME ": timing path conflicts with another output\n";
    return 2;
  }
  for (const auto& p : {output, marksPath, summaryPath}) {
    if (Exists(p)) {
      std::cerr << E88_FILTER_NAME ": " << p << " exists; outputs are never overwritten\n";
      return 2;
    }
  }

  std::string error;
  nda::format::FileReader reader;
  if (!reader.Open(input, error)) {
    std::cerr << E88_FILTER_NAME ": " << error << "\n";
    return 1;
  }
  const auto& info = reader.Info();
  if (run < 0 && !info.hasFileSinkHeader) {
    std::cerr << E88_FILTER_NAME ": the input has no FileSink header; give --run\n";
    return 2;
  }
  const std::uint64_t runNumber = run >= 0 ? static_cast<std::uint64_t>(run) : info.runNumber;
  e88filter::ScFilterRun filter;
  if (!filter.Begin(options, runNumber, marksPath, error)) {
    std::cerr << E88_FILTER_NAME ": " << error << "\n";
    return 2;
  }
  for (const auto& w : filter.Params().warnings) std::cerr << E88_FILTER_NAME ": warning: " << w << "\n";

  std::ofstream out(output, std::ios::binary);
  if (!out) {
    std::cerr << E88_FILTER_NAME ": cannot create " << output << "\n";
    return 1;
  }
  constexpr std::size_t kBlock = 304;  // FileSink header and trailer
  if (info.hasFileSinkHeader) {
    std::vector<char> header;
    if (!ReadBlock(input, 0, kBlock, header)) {
      std::cerr << E88_FILTER_NAME ": cannot read the FileSink header again\n";
      return 1;
    }
    out.write(header.data(), static_cast<std::streamsize>(header.size()));
  }
  std::vector<std::uint64_t> buffer;
  bool complete = false;
  while (maxFrames < 0 || static_cast<long long>(filter.Counts().received) < maxFrames) {
    std::size_t size = 0;
    const auto status = reader.Next(buffer, size, error);
    if (status == nda::format::FileReader::Status::kEnd) {
      complete = true;
      break;
    }
    if (status != nda::format::FileReader::Status::kFrame) {
      std::cerr << E88_FILTER_NAME ": " << error << "\n";
      return 1;
    }
    const auto* frame = reinterpret_cast<const std::uint8_t*>(buffer.data());
    if (filter.Process(frame, size)) {
      std::size_t outSize = size;
      const std::uint8_t* kept = filter.Output(frame, outSize);
      out.write(reinterpret_cast<const char*>(kept), static_cast<std::streamsize>(outSize));
    }
  }
  if (complete && info.hasFileSinkTrailer) {
    std::vector<char> trailer;
    if (!ReadBlock(input, reader.Offset() - kBlock, kBlock, trailer)) {
      std::cerr << E88_FILTER_NAME ": cannot read the FileSink trailer again\n";
      return 1;
    }
    out.write(trailer.data(), static_cast<std::streamsize>(trailer.size()));
  }
  out.close();
  if (!out) {
    std::cerr << E88_FILTER_NAME ": write error on " << output << "\n";
    return 1;
  }
  const std::string summary = filter.End({{"input", e88filter::JsonString(input)},
                                          {"output", e88filter::JsonString(output)},
                                          {"complete", complete ? "true" : "false"}});
  std::ofstream report(summaryPath);
  report << summary;
  report.close();
  if (!report || filter.WriteFailed()) {
    std::cerr << E88_FILTER_NAME ": failed to write marks, timing or summary\n";
    return 1;
  }
  std::cout << summary;
  return 0;
}
