// B2TT-timed SC filter: a time frame passes when an SC pair (SC-OR) lies in a gate around the time predicted for an E16
// trigger from its B2TT record.
//
// The B2TT records of the receiver board carry the time stamp of the partner experiment (E16, 48 bits, `slope` ns per
// tick on the E88 clock) and the E88 time at which the record was made (heartbeat frame number and count). The record is
// made 0 to about 10 us after the trigger, so the E88 time of one record is not precise. For the records of physics
// triggers the filter tracks the lower edge of r = t(record) - slope * timestamp, the minimum over the last `records`
// records: it is the delay of the earliest records. The time of a trigger is then base = slope * timestamp + minimum,
// with an offset that is the same for every trigger, and the SC pair of the particle is at a fixed distance from it.
// A time frame passes when an SC pair has t(SC pair) - base in [gateLoNs, gateHiNs] for a record of the time frame.
//
// The fixed slope does not follow the slow drift of the ratio of the two clocks (tens of ns per second), and the minimum
// over `records` records then lags behind the edge by the drift over the time the records span. With driftBlocks > 0 the
// records are also cut into blocks of `records` records; the lower edge is fitted with a straight line through the
// minima of the last driftBlocks blocks (from two blocks on), and the minimum is taken of r minus that line, so the base
// follows the drift. A block minimum more than jumpNs away from the one before (a step of one of the clocks) starts the
// fit again; the fitted drift is kept over resets, since the clocks keep their ratio over pauses.
// The prediction is ready once `records` records have been seen since the start or since a reset. A reset happens when two
// consecutive records are more than `resetGapNs` apart on the E88 clock (a pause of the beam or of E16) and, with
// resetPerSpill, at every new spill id. Before that the caller decides the time frame otherwise (Ready() tells which).
// The prediction of a record uses the records before it only. A record whose SC pair is in the time frame before it
// (record lag plus the gate, about 1% of the triggers) is not seen.
// This file depends on neither ROOT nor FairMQ.
#pragma once

#include <cstdint>
#include <deque>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

#include "e88/Params.hh"
#include "format/Frames.hh"
#include "format/WordStream.hh"

namespace e88filter {

struct B2ttScConfig {
  double slopeNsPerTick = 0;   // E88 ns per E16 time stamp tick; required (> 0)
  int records = 0;             // records of the sliding minimum; required (>= 1)
  double gateLoNs = 0;         // t(SC pair) - base in [lo, hi]; lo <= hi
  double gateHiNs = 0;
  double resetGapNs = 60e9;    // reset after a gap between records longer than this; <= 0: never
  bool resetPerSpill = false;  // reset at every new spill id
  int triggerType = 0;         // trigger type of the physics triggers (other types are not used)
  double scPairNs = 0;         // max |t(side 0) - t(side 1)| of an SC pair; required (> 0)
  double tdcLsbNs = 0;         // HR-TDC LSB [ns]; required (> 0)
  int b2ttDataType = -1;       // 6-bit type of B2TT records; required (>= 0)
  int driftBlocks = 0;         // > 0: fit the drift of the edge through the minima of up to this many blocks; 0: fixed slope
  double jumpNs = 2000;        // a block minimum this far from the one before starts the drift fit again; > 0
};

// One physics trigger record as the filter uses it (decoded from the words of the receiver).
struct B2ttRecordIn {
  std::uint32_t frame = 0;   // heartbeat frame number of the record
  std::uint16_t count = 0;   // heartbeat count (8 ns) within the frame
  std::uint64_t timestamp = 0;  // E16 time stamp
  int spill = 0;
};

struct B2ttPrediction {
  int records = 0;    // records given
  int predicted = 0;  // of those, records with a prediction
  int resets = 0;     // resets of the calibration among them
};

struct B2ttScResult {
  bool readyAtStart = false;  // the prediction was ready before the first record of the time frame
  bool pass = false;          // an SC pair in the gate of a predicted record (only when the prediction was ready)
  int records = 0;            // physics trigger records of the time frame used
  int predicted = 0;          // of those, records with a prediction
  int coincidences = 0;       // predicted records with an SC pair in the gate
  int scPairs = 0;            // SC pairs of the time frame (0 when no record was predicted: not formed)
  int resets = 0;             // resets in the time frame
};

// One physics trigger record of the last judged time frame; times relative to the heartbeat frame of the time frame [ns].
struct B2ttRecordTime {
  double recordNs = 0;      // when the record was made (heartbeat frame and count)
  bool predicted = false;   // the calibration was ready for it
  double baseNs = 0;        // predicted: the base (slope x time stamp + lower edge)
  bool coincident = false;  // predicted: an SC pair in the gate
};

class B2ttScFilter {
 public:
  bool Configure(const nda::e88::DetectorDef& def, const nda::e88::ChannelMap& map, const B2ttScConfig& config,
                 std::string& error);

  B2ttScResult Judge(const nda::format::TimeFrameView& tf, std::vector<std::uint64_t>* triggerWords = nullptr);

  // Predicts the base of each record of one time frame (in any order; they are used in time order) and feeds them to the
  // calibration, as Judge does, without the SC pairs. RecordTimes() then holds the records (coincident is false).
  // Judge calls it; a replay of the timing file calls it directly with the records of every input time frame.
  B2ttPrediction Predict(std::uint32_t timeFrameId, const std::vector<B2ttRecordIn>& records);

  // Forms the SC pairs of a time frame, as Judge does; times relative to the start of the time frame [ns], sorted.
  const std::vector<double>& FormScPairs(const nda::format::TimeFrameView& tf) {
    MakeScPairs(tf, tf.header->timeFrameId & nda::format::kFrameNumberMask);
    return fScPairs;
  }

  bool Ready() const { return fWindow.size() >= static_cast<std::size_t>(fConfig.records) && fHaveRef; }
  std::uint64_t Resets() const { return fResets; }
  std::uint64_t RecordsSeen() const { return fRecordsSeen; }
  std::size_t ScCounters() const { return fScCounters; }
  // The fitted drift added to the slope [E88 ns per E16 tick] (0 without driftBlocks or before two blocks), and the
  // steps that restarted the fit.
  double Drift() const { return fDrift; }
  std::uint64_t Jumps() const { return fJumps; }
  // The bases of the predicted records of the last judged time frame and its SC pair times (formed only when a record was
  // predicted), both relative to the start of the time frame [ns]. For tests and scans.
  const std::vector<double>& Bases() const { return fBases; }
  const std::vector<double>& ScPairTimes() const { return fScPairs; }
  // Every physics trigger record of the last judged time frame, in time order.
  const std::vector<B2ttRecordTime>& RecordTimes() const { return fRecordTimes; }

 private:
  struct Slot {
    int counter = 0;
    int side = 0;
  };
  struct Sample {
    std::uint64_t index;
    double x;  // time stamp ticks since the reference
    double r;  // t(record) - slope * x
  };
  double Edge(const Sample& s) const { return s.r - fDrift * s.x; }
  void Reset();
  void PushMin(const Sample& s);
  void AddToBlock(const Sample& s);
  double UnwrapFrame(std::uint32_t frame);
  void MakeScPairs(const nda::format::TimeFrameView& tf, std::uint32_t tfFrame);

  B2ttScConfig fConfig;
  nda::format::WordStream fWords;
  std::unordered_map<std::uint64_t, Slot> fChannels;
  std::size_t fScCounters = 0;
  std::vector<std::vector<double>> fTimes[2];
  std::vector<int> fTouched;
  std::vector<double> fScPairs, fBases;
  std::vector<B2ttRecordTime> fRecordTimes;
  // Calibration state, kept across time frames.
  bool fHaveRef = false;
  std::uint32_t fLastFrame = 0;
  std::int64_t fFrames = 0;             // unwrapped frame count of fLastFrame since the reference
  std::uint64_t fTs0 = 0;               // time stamp of the reference
  double fLastRecordNs = 0;
  int fLastSpill = -1;
  std::deque<Sample> fWindow;           // the last `records` samples, in order
  std::deque<Sample> fMin;              // increasing Edge(): the sliding minimum
  std::uint64_t fIndex = 0, fResets = 0, fRecordsSeen = 0;
  // Drift fit: the minimum of the current block, the minima of the last blocks, and the fitted drift.
  Sample fBlockMin{0, 0, 0};
  int fBlockRecords = 0;
  std::deque<Sample> fBlocks;
  double fDrift = 0;
  std::uint64_t fJumps = 0;
};

}  // namespace e88filter
