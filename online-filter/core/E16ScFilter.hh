// E16 trigger and SC coincidence filter: a time frame passes when
//   1. the E16 trigger accept (a single-sided plane of the detector definition, by default TRIG module 0, layer 3) has a
//      leading edge, and
//   2. an SC counter (detector SC, one segment of a module and layer with two sides) has a two-ended pair: a leading edge of
//      side 0 (up) and one of side 1 (down) within `scPairNs`; the mean time of the two is the time of the pair, and
//   3. the time of an SC pair minus the time of an accept edge is inside [coincidenceLoNs, coincidenceHiNs].
// The SC counters are ORed (SC-OR). Pairs are made as in the online analyzer: each leading edge of side 0 takes the nearest
// unused one of side 1 within the window. The accept comes after the particle (the E16 trigger decision takes about 2 us),
// so the window is normally at negative values.
// Hits are taken from all front-end modules of the time frame; times are relative to the heartbeat frame of the time
// frame (frame distance x 524288 ns + TDC x LSB). A coincidence split between two time frames is not seen (window position /
// frame length, about 0.4% for 2 us).
// This file depends on neither ROOT nor FairMQ.
#pragma once

#include <cstdint>
#include <string>
#include <unordered_map>
#include <vector>

#include "e88/Params.hh"
#include "format/Frames.hh"
#include "format/WordStream.hh"

namespace e88filter {

struct E16ScConfig {
  double scPairNs = 0;          // max |t(side 0) - t(side 1)| of an SC pair; required (> 0)
  double coincidenceLoNs = 0;   // t(SC pair) - t(accept) in [lo, hi]; lo <= hi
  double coincidenceHiNs = 0;
  double tdcLsbNs = 0;          // HR-TDC LSB [ns]; required (> 0)
  int b2ttDataType = -1;        // 6-bit type of B2TT records (their payload words are not read as TDC words); -1: none
  std::string acceptDetector = "TRIG";  // plane of the E16 trigger accept
  int acceptModule = 0;
  int acceptLayer = 3;
};

struct E16ScResult {
  bool pass = false;
  int accepts = 0;          // leading edges of the accept in the time frame
  int scPairs = 0;          // SC pairs in the time frame
  int coincidences = 0;     // accept edges with an SC pair inside the window
  std::uint64_t leading = 0;  // SC leading edges seen in the time frame
};

class E16ScFilter {
 public:
  // Returns false with `error` when the configuration or the parameters do not allow the filter (no accept plane or no
  // mapped accept channel, no SC plane with two sides or without mapped channels, a window or the LSB not positive, lo > hi).
  bool Configure(const nda::e88::DetectorDef& def, const nda::e88::ChannelMap& map, const E16ScConfig& config,
                 std::string& error);

  E16ScResult Judge(const nda::format::TimeFrameView& tf);

  // The leading-edge times of the last judged time frame: the accepts (sorted) and the SC pair times (sorted). For scans.
  const std::vector<double>& Accepts() const { return fAccepts; }
  const std::vector<double>& ScPairTimes() const { return fScPairs; }

  std::size_t ScCounters() const { return fScCounters; }
  std::size_t ScChannels() const { return fScChannels; }
  std::size_t AcceptChannels() const { return fAcceptChannels; }

 private:
  struct Slot {
    int counter = 0;  // SC counter, or -1 for the accept
    int side = 0;
  };
  E16ScConfig fConfig;
  nda::format::WordStream fWords;
  std::unordered_map<std::uint64_t, Slot> fChannels;  // (femId << 8 | channel) -> counter and side
  std::size_t fScCounters = 0, fScChannels = 0, fAcceptChannels = 0;
  std::vector<std::vector<double>> fTimes[2];         // per side, per SC counter: leading-edge times [ns]
  std::vector<int> fTouched;
  std::vector<double> fAccepts, fScPairs;
};

}  // namespace e88filter
