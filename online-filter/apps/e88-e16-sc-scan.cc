// Scans a file written by the FileSink for the E16 trigger accept and SC pairs and writes the distributions that set the
// window of the e16-sc filter:
//   <prefix>.dt.csv      t(SC pair) - t(accept) [ns], every accept with every SC pair within +-range, bins of --bin-ns
//   <prefix>.gap.csv     t(accept) - t(previous accept) in the same time frame [ns], 10 ns bins up to 100 us (double pulses,
//                        dead time of the E16 trigger)
//   <prefix>.json        what the files hold and the counts (time frames, time frames with an accept, accepts, SC pairs)
// The accept plane and the pairs are those of the filter (core/E16ScFilter). Times are relative to the heartbeat frame of the
// time frame. Reads the file only. Depends on neither ROOT nor FairMQ.
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

#include "ScFilterRun.hh"
#include "format/FileReader.hh"
#include "format/Frames.hh"

int main(int argc, char** argv) {
  std::string input, param, prefix;
  e88filter::E16ScConfig config;
  config.scPairNs = -1;
  config.tdcLsbNs = -1;
  double range = 5000, binNs = 1;
  long long maxFrames = -1, run = -1;
  for (int i = 1; i < argc; ++i) {
    const std::string a = argv[i];
    auto next = [&]() -> std::string { return i + 1 < argc ? argv[++i] : std::string(); };
    if (a == "--input") input = next();
    else if (a == "--param") param = next();
    else if (a == "--output") prefix = next();
    else if (a == "--run") run = std::atoll(next().c_str());
    else if (a == "--sc-pair-ns") config.scPairNs = std::atof(next().c_str());
    else if (a == "--range-ns") range = std::atof(next().c_str());
    else if (a == "--bin-ns") binNs = std::atof(next().c_str());
    else if (a == "--tdc-lsb-ns") config.tdcLsbNs = std::atof(next().c_str());
    else if (a == "--accept-plane") {  // DETECTOR,MODULE,LAYER
      const std::string v = next();
      const auto c1 = v.find(','), c2 = v.find(',', c1 + 1);
      if (c1 == std::string::npos || c2 == std::string::npos) { std::cerr << "--accept-plane needs DETECTOR,MODULE,LAYER\n"; return 2; }
      config.acceptDetector = v.substr(0, c1);
      config.acceptModule = std::atoi(v.substr(c1 + 1, c2 - c1 - 1).c_str());
      config.acceptLayer = std::atoi(v.substr(c2 + 1).c_str());
    }
    else if (a == "--max-frames") maxFrames = std::atoll(next().c_str());
    else { std::cerr << "unknown option " << a << "\n"; return 2; }
  }
  if (input.empty() || param.empty() || prefix.empty() || !(range > 0) || !(binNs > 0)) {
    std::cerr << "usage: e88-e16-sc-scan --input FILE --param INDEX --output PREFIX [--run N] [--sc-pair-ns NS]\n"
                 "         [--range-ns 5000] [--bin-ns 1] [--tdc-lsb-ns X] [--accept-plane TRIG,0,3] [--max-frames N]\n"
                 "  --sc-pair-ns and --tdc-lsb-ns default to sc_pair_window and tdc_lsb_ns of the settings\n";
    return 2;
  }
  std::string error;
  nda::format::FileReader reader;
  if (!reader.Open(input, error)) { std::cerr << error << "\n"; return 1; }
  if (run < 0) {
    if (!reader.Info().hasFileSinkHeader) { std::cerr << "no FileSink header: give --run\n"; return 1; }
    run = static_cast<long long>(reader.Info().runNumber);
  }
  e88filter::ParamOptions po;
  po.index = param;
  e88filter::Parameters p;
  if (!e88filter::LoadParameters(po, static_cast<std::uint64_t>(run), p, error)) { std::cerr << error << "\n"; return 1; }
  if (!(config.scPairNs > 0)) config.scPairNs = p.settings.Number("sc_pair_window", 0, -1);
  if (!(config.tdcLsbNs > 0)) config.tdcLsbNs = p.settings.Number("tdc_lsb_ns", 0, -1);
  config.b2ttDataType = static_cast<int>(p.settings.Integer("b2tt_data_type", 0, -1));
  config.coincidenceLoNs = -range;
  config.coincidenceHiNs = range;
  e88filter::E16ScFilter filter;
  if (!filter.Configure(p.detectors, p.channels, config, error)) { std::cerr << error << "\n"; return 1; }

  const int nBin = static_cast<int>(std::lround(2 * range / binNs));
  std::vector<std::uint64_t> dt(nBin, 0);
  constexpr int kGapBins = 10000;  // 10 ns bins up to 100 us
  std::vector<std::uint64_t> gap(kGapBins + 1, 0);
  std::uint64_t frames = 0, framesWithAccept = 0, accepts = 0, scPairs = 0, combos = 0, passes = 0;
  std::vector<std::uint64_t> buffer;
  for (;;) {
    if (maxFrames >= 0 && static_cast<long long>(frames) >= maxFrames) break;
    std::size_t size = 0;
    const auto status = reader.Next(buffer, size, error);
    if (status == nda::format::FileReader::Status::kEnd) break;
    if (status != nda::format::FileReader::Status::kFrame) { std::cerr << error << "\n"; return 1; }
    nda::format::TimeFrameView tf;
    if (!nda::format::ParseTimeFrame(reinterpret_cast<const std::uint8_t*>(buffer.data()), size, tf, error)) continue;
    ++frames;
    const auto r = filter.Judge(tf);
    const auto& acc = filter.Accepts();
    const auto& sc = filter.ScPairTimes();
    accepts += acc.size();
    scPairs += sc.size();
    if (!acc.empty()) ++framesWithAccept;
    if (r.pass) ++passes;
    for (std::size_t k = 1; k < acc.size(); ++k) {
      const int g = static_cast<int>((acc[k] - acc[k - 1]) / 10);
      ++gap[g < kGapBins ? g : kGapBins];
    }
    for (double a : acc) {
      for (double s : sc) {
        const double d = s - a;
        if (d < -range || d >= range) continue;
        const int b = static_cast<int>((d + range) / binNs);
        if (b >= 0 && b < nBin) ++dt[b];
        ++combos;
      }
    }
  }
  {
    std::ofstream f(prefix + ".dt.csv");
    f << "dt_ns_low,count\n";
    for (int i = 0; i < nBin; ++i) f << (-range + binNs * i) << ',' << dt[i] << '\n';
  }
  {
    std::ofstream f(prefix + ".gap.csv");
    f << "gap_ns_low,count\n";
    for (int i = 0; i <= kGapBins; ++i)
      if (gap[i]) f << 10 * i << ',' << gap[i] << '\n';
  }
  std::ofstream j(prefix + ".json");
  j << "{\n  \"input\": " << e88filter::JsonString(input) << ",\n  \"run\": " << run << ",\n  \"frames\": " << frames
    << ",\n  \"frames_with_accept\": " << framesWithAccept << ",\n  \"accepts\": " << accepts << ",\n  \"sc_pairs\": " << scPairs
    << ",\n  \"combinations\": " << combos << ",\n  \"frames_with_sc_pair_within_range\": " << passes
    << ",\n  \"range_ns\": " << range << ",\n  \"bin_ns\": " << binNs << ",\n  \"sc_pair_ns\": " << config.scPairNs
    << ",\n  \"tdc_lsb_ns\": " << config.tdcLsbNs << ",\n  \"accept_plane\": "
    << e88filter::JsonString(config.acceptDetector + " " + std::to_string(config.acceptModule) + " " + std::to_string(config.acceptLayer))
    << ",\n  \"accept_channels\": " << filter.AcceptChannels() << ",\n  \"sc_counters\": " << filter.ScCounters()
    << ",\n  \"dt\": \"t(SC pair) - t(accept)\"\n}\n";
  std::cout << "frames " << frames << " with_accept " << framesWithAccept << " accepts " << accepts << " sc_pairs " << scPairs
            << " combinations " << combos << "\n";
  return 0;
}
