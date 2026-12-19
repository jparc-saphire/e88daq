// SC and MRPC coincidence filter: a time frame passes when
//   1. an SC counter (detector SC, one segment of a module and layer with two sides) has a two-ended pair: a leading edge
//      of side 0 (up) and one of side 1 (down) within `scPairNs`; the mean time of the two is the time of the pair,
//   2. an MRPC counter (detector MRPC, one segment with two sides) has a pair within `mrpcPairNs`, and
//   3. the mean time of an MRPC pair minus the mean time of an SC pair is inside [coincidenceLoNs, coincidenceHiNs].
// The counters of a detector are ORed: step 3 takes any SC pair and any MRPC pair (SC-OR and MRPC-OR). Pairs are made as
// in the online analyzer: each leading edge of side 0 takes the nearest unused one of side 1 within the window.
// Hits are taken from all front-end modules of the time frame; times are relative to the heartbeat frame of the time
// frame (frame distance x 524288 ns + TDC x LSB). A coincidence split between two time frames is not seen.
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

struct ScMrpcConfig {
  double scPairNs = 0;          // max |t(side 0) - t(side 1)| of an SC pair; required (> 0)
  double mrpcPairNs = 0;        // same for MRPC; required (> 0)
  double coincidenceLoNs = 0;   // t(MRPC pair) - t(SC pair) in [lo, hi]; lo <= hi
  double coincidenceHiNs = 0;
  double tdcLsbNs = 0;          // HR-TDC LSB [ns]; required (> 0)
  int b2ttDataType = -1;        // 6-bit type of B2TT records (their payload words are not read as TDC words); -1: none
  double allScPairNs = 0;      // positive: retain every eligible SC and MRPC edge in Prune only
};

struct ScMrpcResult {
  bool pass = false;
  int scPairs = 0;         // SC pairs in the time frame
  int mrpcPairs = 0;       // MRPC pairs in the time frame
  int coincidences = 0;    // MRPC pairs with an SC pair inside the window
  std::uint64_t leading = 0;  // SC and MRPC leading edges seen in the time frame
};

// What Prune() removed from one time frame.
struct ScMrpcPruneResult {
  std::uint64_t leadingKept = 0, leadingDropped = 0;    // SC and MRPC leading edges with and without a two-ended pair
  std::uint64_t trailingKept = 0, trailingDropped = 0;  // their trailing edges
  std::uint64_t sizesRewritten = 0;                     // second delimiters whose transferred size was changed
};

class ScMrpcFilter {
 public:
  // Returns false with `error` when the configuration or the parameters do not allow the filter (no SC or no MRPC plane
  // with two sides or without mapped channels, a window or the LSB not positive, lo > hi).
  bool Configure(const nda::e88::DetectorDef& def, const nda::e88::ChannelMap& map, const ScMrpcConfig& config,
                 std::string& error);

  ScMrpcResult Judge(const nda::format::TimeFrameView& tf);

  // Writes a copy of the time frame `tf` (parsed from `data`) into `out` without the SC and MRPC hits that formed no
  // two-ended pair, with the pairs made as in Judge (windows of the configuration, whatever the SC-MRPC coincidence).
  // A leading edge of a counter side that is in no pair is dropped, and with it the trailing edge of the same channel
  // that belongs to it. The words of a frame are not in time order (the leading edges of a channel come first, then its
  // trailing edges), so the edges of a channel are put in time order and a trailing edge goes with the latest leading
  // edge before it that has none yet. A trailing edge with no leading edge before it in the time frame is dropped.
  // Words of the other channels, the delimiters and the headers are kept; the header lengths and the transferred size of
  // the second delimiter are rewritten for the words written (CopyKeptWords).
  void Prune(const nda::format::TimeFrameView& tf, const std::uint8_t* data, std::vector<std::uint8_t>& out,
             ScMrpcPruneResult& result);

  // The SC pair time of each coincidence of the last judged time frame (the earliest SC pair in the window of the MRPC
  // pair), relative to the heartbeat frame of the time frame [ns], in increasing order.
  const std::vector<double>& CoincidenceTimes() const { return fCoincidences; }

  std::size_t ChannelsUsed() const { return fChannels.size(); }
  std::size_t ScCounters() const { return fScCounters; }
  std::size_t MrpcCounters() const { return fMrpcCounters; }

 private:
  struct Slot {
    int counter = 0;
    int side = 0;
  };
  ScMrpcConfig fConfig;
  nda::format::WordStream fWords;
  std::unordered_map<std::uint64_t, Slot> fChannels;  // (femId << 8 | channel) -> counter and side
  std::vector<int> fCounterGroup;                     // per counter: 0 SC, 1 MRPC
  std::size_t fScCounters = 0, fMrpcCounters = 0;
  std::vector<std::vector<double>> fTimes[2];         // per side, per counter: leading-edge times [ns]
  std::vector<int> fTouched;
  std::vector<double> fCoincidences;
  struct Hit {
    double time = 0;
    std::size_t word = 0;  // index in the flat list of words of the time frame
  };
  std::vector<std::vector<Hit>> fHits[2];  // Prune: per side, per counter
  std::vector<char> fKeep;                 // Prune: per word of the time frame
};

}  // namespace e88filter
