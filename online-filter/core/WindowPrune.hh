// Keeps only the TDC edges of a time frame that are inside time windows.
//
// The windows are given relative to the heartbeat frame of the time frame [ns] and may overlap: their union is kept, and
// no word is written twice. A leading edge of an HR-TDC channel is kept when it is inside a window [lo, hi]; a trailing
// edge when it is inside [lo, hi + trailingNs], so that the trailing edge of a leading edge near the end of a window, which
// gives the time over threshold, is kept too. The channels of the planes given as whole (the E88 trigger and the MR clock,
// for example) keep all their edges. Words that are not TDC edges (delimiters, throttling words, the records of the
// receiver board) are kept, and so are the edges of the heartbeat frames that cannot be placed in time (no first delimiter)
// and of the modules that are not HR-TDC. The header lengths and the transferred sizes of the delimiters are rewritten for
// the words written (CopyKeptWords).
// Times are frame distance x 524288 ns + TDC x LSB, as in the filters. A window that extends past the time frame keeps
// only the edges of this time frame.
// This file depends on neither ROOT nor FairMQ.
#pragma once

#include <cstdint>
#include <string>
#include <unordered_set>
#include <utility>
#include <vector>

#include "e88/Params.hh"
#include "format/Frames.hh"
#include "format/WordStream.hh"

namespace e88filter {

struct WindowPruneConfig {
  double tdcLsbNs = 0;        // HR-TDC LSB [ns]; required (> 0)
  int b2ttDataType = -1;      // 6-bit type of B2TT records (their payload words are not read as TDC words); -1: none
  double trailingNs = 0;      // trailing edges are kept up to this much after the end of a window (>= 0)
  std::vector<int> wholePlanes;  // indices in the detector definition of the planes whose edges are all kept
};

struct WindowPruneResult {
  std::uint64_t windows = 0;                            // windows after the union
  std::uint64_t wordsIn = 0, wordsOut = 0;              // words of the heartbeat frames
  std::uint64_t leadingKept = 0, leadingDropped = 0;    // HR-TDC leading edges of the channels that are not whole
  std::uint64_t trailingKept = 0, trailingDropped = 0;  // and their trailing edges
  std::uint64_t wholeEdges = 0;                         // edges of the whole channels
  std::uint64_t sizesRewritten = 0;                     // second delimiters whose transferred size was changed
};

class WindowPrune {
 public:
  bool Configure(const nda::e88::DetectorDef& def, const nda::e88::ChannelMap& map, const WindowPruneConfig& config,
                 std::string& error);

  // Writes into `out` the copy of `tf` (parsed from `data`) with the edges inside `windows` (pairs lo, hi), the edges of the
  // whole channels and the other words.
  void Prune(const nda::format::TimeFrameView& tf, const std::uint8_t* data,
             const std::vector<std::pair<double, double>>& windows, std::vector<std::uint8_t>& out,
             WindowPruneResult& result);

  // The leading edges of the channels of plane `plane` (index in the detector definition) in `tf`, relative to the
  // heartbeat frame of the time frame [ns], in increasing order.
  void LeadingTimes(const nda::format::TimeFrameView& tf, int plane, std::vector<double>& out) const;

  std::size_t WholeChannels() const { return fWhole.size(); }

 private:
  WindowPruneConfig fConfig;
  nda::format::WordStream fWords;
  std::unordered_set<std::uint64_t> fWhole;              // (femId << 8 | channel) of the whole planes
  std::vector<std::pair<std::uint64_t, int>> fPlaneOf;   // address -> plane, for LeadingTimes
  std::vector<std::pair<double, double>> fLead, fTrail;  // unions of the windows
  std::vector<char> fKeep;
};

}  // namespace e88filter
