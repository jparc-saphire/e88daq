// One run of a filter, shared by the file versions and the FairMQ device. Available kinds:
//   sc        SC coincidence filter with the unbiased prescale: loads the E88 parameters for the run and keeps the
//             time frames with an SC up/down pair, and the prescaled ones
//   sc-mrpc    SC and MRPC coincidence with the unbiased prescale: keeps the time frames with an SC pair and an MRPC pair
//             (up and down of a counter) whose mean times are within the SC-MRPC window (SC-OR and MRPC-OR), and the prescaled ones
//   sc-mrpc-pairs  the same selection as sc-mrpc, and in the time frames kept for the coincidence the SC and MRPC hits that formed
//             no up/down pair are removed (the prescaled time frames are kept whole)
//   trigger   E88 trigger filter with the unbiased prescale: keeps the time frames with a leading edge of the trigger
//             (TRIG module 0, layer 0: Trigger PS OR A or B), and the prescaled ones
//   e16-sc    E16 trigger and SC coincidence with the unbiased prescale: keeps the time frames with an SC pair whose time
//             minus the time of an E16 trigger accept edge (TRIG module 0, layer 3) is inside the E16-SC window, and the prescaled ones
//   b2tt-sc   B2TT-timed SC filter with the unbiased prescale: predicts the time of each E16 physics trigger from its B2TT
//             record (E16 time stamp, calibrated on the lower edge of the record times) and keeps the time frames with an SC pair
//             in the gate around it; until the calibration is ready (start of the run, after a pause) it decides as sc-mrpc-pairs
//   b2tt-sc-qa  B2TT selection with all compatible pairs, hashed whole frames and a timing file
//   b2tt-sc-win the selection of b2tt-sc-qa (hashed whole frames, timing file); the time frames kept for B2TT-SC or SC-MRPC keep
//             only the edges in time windows: around the base of each predicted record, around the time of each record without
//             a prediction, and around the SC pair of each SC-MRPC coincidence; the E88 trigger (TRIG 0 0) and the MR clock
//             (TRIG 0 2) keep all their edges
//   prescale  plain prescale: keeps one time frame out of N by position; no parameters, the content is not read
// It writes the marks of the kept time frames and the summary. The caller writes or sends what Output() returns for a kept time
// frame: the original frame or a pruned copy for the pair and B2TT kinds.
// This file depends on neither ROOT nor FairMQ.
#pragma once

#include <cstdint>
#include <cstdio>
#include <memory>
#include <fstream>
#include <map>
#include <string>
#include <vector>

#include "B2ttScFilter.hh"
#include "E16ScFilter.hh"
#include "Params.hh"
#include "Prescale.hh"
#include "ScMrpcFilter.hh"
#include "ScPairFilter.hh"
#include "TriggerFilter.hh"
#include "WindowPrune.hh"
#include "format/Frames.hh"

namespace e88filter {

enum class FilterKind { kSc, kPrescale, kTrigger, kScMrpc, kScMrpcPairs, kE16Sc, kB2ttSc, kB2ttScQa, kB2ttScWin };
inline bool IsB2tt(FilterKind k) { return k == FilterKind::kB2ttSc || k == FilterKind::kB2ttScQa || k == FilterKind::kB2ttScWin; }
// The kinds with the QA selection: hashed prescale, QA defaults and the timing file.
inline bool IsB2ttQa(FilterKind k) { return k == FilterKind::kB2ttScQa || k == FilterKind::kB2ttScWin; }
inline const char* KindName(FilterKind k) {
  return k == FilterKind::kSc ? "sc_pair" : k == FilterKind::kTrigger ? "trigger" : k == FilterKind::kE16Sc ? "e16_sc" : k == FilterKind::kB2ttScWin ? "b2tt_sc_win" : k == FilterKind::kB2ttScQa ? "b2tt_sc_qa" : k == FilterKind::kB2ttSc ? "b2tt_sc" : k == FilterKind::kScMrpc ? "sc_mrpc" : k == FilterKind::kScMrpcPairs ? "sc_mrpc_pairs" : "prescale";
}
// The word of the options and of the run settings (the names ParseKind takes, the current ones).
inline const char* KindToken(FilterKind k) {
  return k == FilterKind::kSc ? "sc" : k == FilterKind::kTrigger ? "trigger" : k == FilterKind::kE16Sc ? "e16-sc" : k == FilterKind::kB2ttScWin ? "b2tt-sc-win" : k == FilterKind::kB2ttScQa ? "b2tt-sc-qa" : k == FilterKind::kB2ttSc ? "b2tt-sc" : k == FilterKind::kScMrpc ? "sc-mrpc" : k == FilterKind::kScMrpcPairs ? "sc-mrpc-pairs" : "prescale";
}
// "sc", "sc-mrpc", "sc-mrpc-pairs", "e16-sc", "b2tt-sc", "b2tt-sc-qa", "b2tt-sc-win", "prescale" or "trigger"; false for
// anything else.
inline bool ParseKind(const std::string& s, FilterKind& k) {
  if (s == "sc") k = FilterKind::kSc;
  else if (s == "prescale") k = FilterKind::kPrescale;
  else if (s == "trigger") k = FilterKind::kTrigger;
  else if (s == "e16-sc") k = FilterKind::kE16Sc;
  else if (s == "b2tt-sc-qa") k = FilterKind::kB2ttScQa;
  else if (s == "b2tt-sc-win") k = FilterKind::kB2ttScWin;
  else if (s == "b2tt-sc") k = FilterKind::kB2ttSc;
  else if (s == "sc-mrpc" || s == "scmrpc") k = FilterKind::kScMrpc;  // "scmrpc": the first name of the kind
  else if (s == "sc-mrpc-pairs" || s == "scmrpcslim") k = FilterKind::kScMrpcPairs;
  else return false;
  return true;
}
// Suffix of the output names: run<NNNNNN>_<suffix>.dat
inline const char* KindSuffix(FilterKind k) {
  return k == FilterKind::kSc ? "sc" : k == FilterKind::kTrigger ? "trig" : k == FilterKind::kE16Sc ? "e16-sc" : k == FilterKind::kB2ttScWin ? "b2tt-sc-win" : k == FilterKind::kB2ttScQa ? "b2tt-sc-qa" : k == FilterKind::kB2ttSc ? "b2tt-sc" : k == FilterKind::kScMrpc ? "sc-mrpc" : k == FilterKind::kScMrpcPairs ? "sc-mrpc-pairs" : "ps";
}

struct ScFilterOptions {
  FilterKind kind = FilterKind::kSc;
  ParamOptions param;         // every kind but prescale
  double windowNs = -1;        // <= 0: sc_pair_window of the settings
  double mrpcWindowNs = -1;    // sc-mrpc: <= 0: mrpc_pair_window of the settings
  bool haveScMrpcWindow = false;  // sc-mrpc: false: e88sw_mrpc of the settings
  double scMrpcLoNs = 0, scMrpcHiNs = 0;  // sc-mrpc: t(MRPC pair) - t(SC pair) in [lo, hi]
  bool haveE16ScWindow = false;  // e16-sc: false: e16_sc of the settings
  double e16ScLoNs = 0, e16ScHiNs = 0;  // e16-sc: t(SC pair) - t(E16 trigger accept) in [lo, hi]
  // b2tt-sc (also takes the sc-mrpc windows for the time frames before the calibration is ready):
  double b2ttSlope = -1;        // <= 0: b2tt_slope of the settings
  int b2ttRecords = -1;         // <= 0: b2tt_records of the settings
  bool haveB2ttGate = false;    // false: b2tt_sc of the settings
  double b2ttGateLoNs = 0, b2ttGateHiNs = 0;  // t(SC pair) - base in [lo, hi]
  double b2ttResetGapS = 60;    // reset the calibration after a gap between records longer than this [s]; <= 0: never
  bool b2ttResetPerSpill = false;
  int b2ttTriggerType = 0;      // trigger type of the physics triggers
  int b2ttDriftBlocks = -1;     // blocks of the drift fit of the edge; < 0: 8 for b2tt-sc-qa and b2tt-sc-win, 0 (fixed slope) otherwise
  double b2ttJumpNs = 2000;     // a step of the edge larger than this restarts the drift fit
  // b2tt-sc-win: the windows kept [ns]; each pair is relative to the base of a predicted record, to the time of a record
  // without a prediction, and to the SC pair of an SC-MRPC coincidence; trailing edges are kept up to winTrailingNs later.
  bool haveWinB2tt = false, haveWinRecord = false, haveWinScMrpc = false;
  double winB2ttLoNs = 0, winB2ttHiNs = 0, winRecordLoNs = 0, winRecordHiNs = 0, winScMrpcLoNs = 0, winScMrpcHiNs = 0;
  double winTrailingNs = -1;    // < 0: the default
  double winT1SearchNs = 5000;  // residual t(T1) - base: the nearest T1 within this distance
  double tdcLsbNs = -1;        // <= 0: tdc_lsb_ns of the settings
  std::vector<int> modules;    // SC modules; empty: every SC plane with two sides
  std::vector<int> triggerSegments;  // trigger: segments of TRIG module 0, layer 0; empty: every mapped segment
  std::uint64_t prescale = 0;  // required, >= 1
  std::uint64_t prescaleOffset = 0;
};

struct ScFilterCounts {
  std::uint64_t received = 0, kept = 0, scPass = 0, prescaled = 0, prescaleOnly = 0, malformed = 0;
  std::uint64_t bytesIn = 0, bytesOut = 0, scLeading = 0;
  std::uint64_t scMrpcPass = 0, scPairsSeen = 0, mrpcPairsSeen = 0;  // sc-mrpc kind
  std::uint64_t prunedFrames = 0;  // sc-mrpc-pairs: time frames written without the unpaired hits
  ScMrpcPruneResult pruned;      // sc-mrpc-pairs: hits of those time frames, summed
  std::uint64_t triggerPass = 0, triggerEdges = 0;  // trigger kind: time frames with an edge, edges seen
  std::uint64_t e16ScPass = 0, e16Accepts = 0, e16ScCoincidences = 0;
  // b2tt-sc kind: time frames decided with the B2TT gate and before the calibration was ready, kept by the gate, records seen,
  // records with a prediction, predicted records with an SC pair in the gate
  std::uint64_t b2ttReadyFrames = 0, b2ttWarmupFrames = 0, b2ttPass = 0, b2ttRecords = 0, b2ttPredicted = 0, b2ttCoincidences = 0;
  std::uint64_t b2ttRecordsKept = 0;     // b2tt kinds: records in the time frames written  // e16-sc kind: time frames kept, accept edges, coincident accepts
  std::map<int, std::uint64_t> passByFirstModule;
  // b2tt-sc-win: time frames written with the windows, and the sums of their pruning
  std::uint64_t windowedFrames = 0;
  WindowPruneResult windowed;
  std::uint64_t pairSizesRewritten = 0;  // pair kinds: delimiters whose transferred size was changed
  std::vector<float> t1Residuals;        // b2tt-sc-win: t(T1) - base of the predicted records [ns]
};

class ScFilterRun {
 public:
  // Loads the parameters for `run`, configures the filter and creates the marks file (never overwritten).
  bool Begin(const ScFilterOptions& options, std::uint64_t run, const std::string& marksPath, std::string& error);
  // Judges one time frame (8-byte aligned). Returns true when it is kept; the mark is then written.
  bool Process(const std::uint8_t* data, std::size_t size);
  // The bytes to write or send for the time frame just kept by Process(): `data` itself, or the pruned copy
  // without the unpaired SC and MRPC hits (valid until the next Process()). `size` is the input size on entry, the output size on return.
  const std::uint8_t* Output(const std::uint8_t* data, std::size_t& size) const {
    if (!fUsePruned) return data;
    size = fPruned.size();
    return fPruned.data();
  }
  // Closes the marks file and returns the summary as JSON; `extra` is added as further "key": value lines.
  std::string End(const std::vector<std::pair<std::string, std::string>>& extra = {});

  bool WriteFailed() const { return fWriteFailed; }
  const ScFilterCounts& Counts() const { return fCounts; }
  const Parameters& Params() const { return fParams; }
  const std::string& LastError() const { return fLastError; }

 private:
  bool BeginSc(const ScFilterOptions& options, std::uint64_t run, std::string& error);
  bool BeginScMrpc(const ScFilterOptions& options, std::uint64_t run, std::string& error);
  bool BeginTrigger(const ScFilterOptions& options, std::uint64_t run, std::string& error);
  bool BeginE16Sc(const ScFilterOptions& options, std::uint64_t run, std::string& error);
  bool BeginB2ttSc(const ScFilterOptions& options, std::uint64_t run, std::string& error);
  void JudgeScMrpc(const std::uint8_t* data, ScMrpcResult& m, std::string& reasons, bool whole = false);
  void PruneScMrpc(const std::uint8_t* data);
  void PruneWindows(const std::uint8_t* data, bool b2ttPass, bool scMrpcPass);
  void AddT1Residuals();
  WindowPrune fWindow;
  WindowPruneConfig fWindowConfig;
  int fT1Plane = -1, fMrClockPlane = -1;
  std::vector<double> fT1Times;
  std::vector<std::pair<double, double>> fWindows;
  WindowPruneResult fLastWindow;
  ScFilterOptions fOptions;
  Parameters fParams;
  ScPairConfig fConfig;
  ScPairFilter fFilter;
  ScMrpcFilter fScMrpc;
  ScMrpcConfig fScMrpcConfig;
  TriggerFilter fTrigger;
  TriggerConfig fTriggerConfig;
  E16ScFilter fE16Sc;
  E16ScConfig fE16ScConfig;
  B2ttScFilter fB2tt;
  B2ttScConfig fB2ttConfig;
  Prescale fPrescale;
  ScFilterCounts fCounts;
  std::uint64_t fRun = 0;
  std::string fMarksPath;
  std::ofstream fMarks;
  void WriteTiming(std::uint32_t id, std::size_t size, std::size_t output, unsigned flags);
  std::unique_ptr<std::FILE, decltype(&std::fclose)> fTiming{nullptr, &std::fclose};
  std::vector<std::uint64_t> fTriggerWords;
  bool fWriteFailed = false;
  nda::format::TimeFrameView fView;
  std::string fLastError;
  std::vector<std::uint8_t> fPruned;
  bool fUsePruned = false;
};

std::string JsonString(const std::string& s);

}  // namespace e88filter
