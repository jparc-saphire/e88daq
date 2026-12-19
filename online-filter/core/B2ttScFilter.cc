#include "B2ttScFilter.hh"

#include <algorithm>
#include <cmath>

#include "e88/B2ttRecord.hh"
#include "format/TdcWord.hh"

namespace e88filter {

namespace {

constexpr double kFrameNs = 65536 * 8.0;  // one heartbeat frame

long SignedFrameDiff(std::uint32_t frame, std::uint32_t reference) {
  long d = static_cast<long>(nda::format::FrameDistance(reference, frame));
  if (d >= (1L << 23)) d -= (1L << 24);
  return d;
}

void MakePairs(std::vector<double>& a, std::vector<double>& b, double window, std::vector<double>& means) {
  std::sort(a.begin(), a.end());
  std::sort(b.begin(), b.end());
  std::vector<char> used(b.size(), 0);
  for (double ta : a) {
    auto it = std::lower_bound(b.begin(), b.end(), ta - window);
    int best = -1;
    double bestDt = 0;
    for (; it != b.end() && *it <= ta + window; ++it) {
      const int j = static_cast<int>(it - b.begin());
      const double dt = ta - *it;
      if (!used[j] && (best < 0 || std::fabs(dt) < std::fabs(bestDt))) {
        best = j;
        bestDt = dt;
      }
    }
    if (best < 0) continue;
    used[best] = 1;
    means.push_back(0.5 * (ta + b[best]));
  }
}

}  // namespace

bool B2ttScFilter::Configure(const nda::e88::DetectorDef& def, const nda::e88::ChannelMap& map,
                             const B2ttScConfig& config, std::string& error) {
  if (!(config.slopeNsPerTick > 0)) {
    error = "the B2TT slope (E88 ns per E16 tick) must be positive";
    return false;
  }
  if (config.records < 1) {
    error = "the number of B2TT records of the calibration must be at least 1";
    return false;
  }
  if (config.gateLoNs > config.gateHiNs) {
    error = "the B2TT-SC gate has its low edge above its high edge";
    return false;
  }
  if (!(config.scPairNs > 0) || !(config.tdcLsbNs > 0)) {
    error = "the SC pair window and the TDC LSB must be positive";
    return false;
  }
  if (config.b2ttDataType < 0) {
    error = "the data type of the B2TT records is needed (b2tt_data_type of the settings)";
    return false;
  }
  if (config.driftBlocks < 0 || !(config.jumpNs > 0)) {
    error = "the drift blocks of the B2TT calibration must not be negative and the jump must be positive";
    return false;
  }
  fConfig = config;
  fWords = nda::format::WordStream{};
  fWords.AddRecordType(static_cast<std::uint8_t>(config.b2ttDataType));
  std::vector<int> firstCounter(def.planes.size(), -1);
  fScCounters = 0;
  for (std::size_t pi = 0; pi < def.planes.size(); ++pi) {
    const auto& p = def.planes[pi];
    if (p.detector != "SC" || p.nSides != 2) continue;
    firstCounter[pi] = static_cast<int>(fScCounters);
    fScCounters += static_cast<std::size_t>(p.nSegments);
  }
  if (fScCounters == 0) {
    error = "the detector definition has no SC plane with two sides";
    return false;
  }
  fChannels.clear();
  for (const auto& c : map.channels) {
    const int first = firstCounter[c.plane];
    if (first < 0 || c.side > 1) continue;
    fChannels[nda::e88::ChannelMap::Address(c.femId, c.channel)] = Slot{first + c.segment, c.side};
  }
  if (fChannels.empty()) {
    error = "the channel map has no channel of the SC planes";
    return false;
  }
  for (auto& side : fTimes) side.assign(fScCounters, {});
  fTouched.clear();
  fHaveRef = false;
  fFrames = 0;
  fLastSpill = -1;
  fIndex = fResets = fRecordsSeen = 0;
  fDrift = 0;
  fJumps = 0;
  Reset();
  fResets = 0;
  return true;
}

void B2ttScFilter::Reset() {
  fWindow.clear();
  fMin.clear();
  fBlocks.clear();
  fBlockRecords = 0;
  ++fResets;
}

void B2ttScFilter::PushMin(const Sample& s) {
  const double e = Edge(s);
  while (!fMin.empty() && Edge(fMin.back()) >= e) fMin.pop_back();
  fMin.push_back(s);
}

// Blocks of `records` records: the minimum of each, a straight line through the last minima, and the sliding minimum
// taken again relative to the new line.
void B2ttScFilter::AddToBlock(const Sample& s) {
  if (fConfig.driftBlocks <= 0) return;
  if (fBlockRecords == 0 || Edge(s) < Edge(fBlockMin)) fBlockMin = s;
  if (++fBlockRecords < fConfig.records) return;
  fBlockRecords = 0;
  if (!fBlocks.empty() && std::fabs(Edge(fBlockMin) - Edge(fBlocks.back())) > fConfig.jumpNs) {
    fBlocks.clear();
    ++fJumps;
  }
  fBlocks.push_back(fBlockMin);
  while (fBlocks.size() > static_cast<std::size_t>(fConfig.driftBlocks)) fBlocks.pop_front();
  if (fBlocks.size() < 2) return;
  double mx = 0, mr = 0;
  for (const auto& b : fBlocks) {
    mx += b.x;
    mr += b.r;
  }
  mx /= static_cast<double>(fBlocks.size());
  mr /= static_cast<double>(fBlocks.size());
  double sxx = 0, sxr = 0;
  for (const auto& b : fBlocks) {
    sxx += (b.x - mx) * (b.x - mx);
    sxr += (b.x - mx) * (b.r - mr);
  }
  if (!(sxx > 0)) return;
  fDrift = sxr / sxx;
  fMin.clear();
  for (const auto& w : fWindow) PushMin(w);
}

double B2ttScFilter::UnwrapFrame(std::uint32_t frame) {
  fFrames += SignedFrameDiff(frame & nda::format::kFrameNumberMask, fLastFrame);
  fLastFrame = frame & nda::format::kFrameNumberMask;
  return static_cast<double>(fFrames);
}

void B2ttScFilter::MakeScPairs(const nda::format::TimeFrameView& tf, std::uint32_t tfFrame) {
  for (int c : fTouched) {
    fTimes[0][c].clear();
    fTimes[1][c].clear();
  }
  fTouched.clear();
  fScPairs.clear();
  for (const auto& stf : tf.subFrames) {
    const auto kind = nda::format::KindOfFemType(stf.header->femType);
    if (kind != nda::format::TdcKind::kHighResolution) continue;
    const std::uint32_t fem = stf.header->femId;
    for (const auto& hbf : stf.frames) {
      bool haveFrame = false;
      std::uint32_t frame = 0;
      for (std::size_t i = hbf.nWords; i-- > 0;) {
        if (nda::format::HeadOf(hbf.words[i]) == nda::format::kHeartbeat1) {
          frame = nda::format::DecodeHeartbeat1(hbf.words[i]).frameNumber;
          haveFrame = true;
          break;
        }
      }
      if (!haveFrame) continue;
      const double frameStart = static_cast<double>(SignedFrameDiff(frame, tfFrame)) * kFrameNs;
      fWords.ForEach(hbf, [&](std::uint64_t w, nda::format::WordRole role, std::size_t) {
        if (role != nda::format::WordRole::kWord || nda::format::HeadOf(w) != nda::format::kLeading) return;
        const auto hit = nda::format::DecodeTdc(w, kind);
        const auto it = fChannels.find(nda::e88::ChannelMap::Address(fem, static_cast<int>(hit.channel)));
        if (it == fChannels.end()) return;
        const Slot& s = it->second;
        if (fTimes[0][s.counter].empty() && fTimes[1][s.counter].empty()) fTouched.push_back(s.counter);
        fTimes[s.side][s.counter].push_back(frameStart + hit.tdc * fConfig.tdcLsbNs);
      });
    }
  }
  for (int c : fTouched) {
    auto& a = fTimes[0][c];
    auto& b = fTimes[1][c];
    if (!a.empty() && !b.empty()) MakePairs(a, b, fConfig.scPairNs, fScPairs);
  }
  std::sort(fScPairs.begin(), fScPairs.end());
}

B2ttPrediction B2ttScFilter::Predict(std::uint32_t timeFrameId, const std::vector<B2ttRecordIn>& recs) {
  B2ttPrediction result;
  fRecordTimes.clear();
  if (recs.empty()) return result;
  const std::uint32_t tfFrame = timeFrameId & nda::format::kFrameNumberMask;
  if (!fHaveRef) {
    fHaveRef = true;
    fLastFrame = recs.front().frame & nda::format::kFrameNumberMask;
    fFrames = 0;
    fTs0 = recs.front().timestamp;
    fLastRecordNs = 0;
    fLastSpill = recs.front().spill;
  }
  const double tfStart = UnwrapFrame(tfFrame) * kFrameNs;
  struct Timed {
    double t;
    double x;
    int spill;
  };
  std::vector<Timed> timed;
  timed.reserve(recs.size());
  for (const auto& r : recs) {
    const double t = UnwrapFrame(r.frame) * kFrameNs + r.count * nda::e88::kHeartbeatCountNs;
    const double x = static_cast<double>(static_cast<std::int64_t>(r.timestamp - fTs0));
    timed.push_back(Timed{t, x, r.spill});
  }
  std::sort(timed.begin(), timed.end(), [](const Timed& a, const Timed& b) { return a.t < b.t; });
  const std::uint64_t resetsBefore = fResets;
  for (const auto& r : timed) {
    ++result.records;
    ++fRecordsSeen;
    if ((fConfig.resetGapNs > 0 && fRecordsSeen > 1 && r.t - fLastRecordNs > fConfig.resetGapNs) ||
        (fConfig.resetPerSpill && r.spill != fLastSpill))
      Reset();
    fLastRecordNs = r.t;
    fLastSpill = r.spill;
    B2ttRecordTime rt;
    rt.recordNs = r.t - tfStart;
    if (fWindow.size() >= static_cast<std::size_t>(fConfig.records)) {
      // base = slope * x + the lower edge of r, the edge following the fitted drift
      rt.predicted = true;
      rt.baseNs = (fConfig.slopeNsPerTick + fDrift) * r.x + Edge(fMin.front()) - tfStart;
      ++result.predicted;
    }
    fRecordTimes.push_back(rt);
    // Slide the window: drop the oldest sample, push this one.
    if (fWindow.size() >= static_cast<std::size_t>(fConfig.records)) {
      const auto old = fWindow.front().index;
      fWindow.pop_front();
      if (!fMin.empty() && fMin.front().index == old) fMin.pop_front();
    }
    const Sample s{fIndex++, r.x, r.t - fConfig.slopeNsPerTick * r.x};
    fWindow.push_back(s);
    PushMin(s);
    AddToBlock(s);
  }
  result.resets = static_cast<int>(fResets - resetsBefore);
  return result;
}

B2ttScResult B2ttScFilter::Judge(const nda::format::TimeFrameView& tf, std::vector<std::uint64_t>* triggerWords) {
  if (triggerWords) triggerWords->clear();
  B2ttScResult result;
  result.readyAtStart = Ready();
  fBases.clear();
  fScPairs.clear();
  fRecordTimes.clear();
  // Physics trigger records of the time frame, from every sub time frame.
  std::vector<B2ttRecordIn> recs;
  std::vector<std::uint64_t> words;
  for (const auto& stf : tf.subFrames) {
    for (const auto& hbf : stf.frames) {
      words.clear();
      std::size_t want = 0;
      fWords.ForEach(hbf, [&](std::uint64_t w, nda::format::WordRole role, std::size_t n) {
        if (role == nda::format::WordRole::kWord) return;
        if (role == nda::format::WordRole::kRecordHeader) {
          if (nda::format::HeadOf(w) != (fConfig.b2ttDataType & 0x3F)) return;
          words.assign(1, w);
          want = n;
        } else if (!words.empty()) {
          words.push_back(w);
        }
        if (!words.empty() && words.size() == want) {
          nda::e88::B2ttRecord r;
          if (nda::e88::DecodeB2ttRecord(words.data(), words.size(), r) && r.recordType == nda::e88::B2ttRecord::kTrigger &&
              r.formatVersion == 2 && r.timeValid && r.triggerType == fConfig.triggerType) {
            B2ttRecordIn in;
            in.frame = r.frameNumber;
            in.count = r.heartbeatCount;
            in.timestamp = r.timestamp;
            in.spill = r.spillId;
            recs.push_back(in);
            if (triggerWords) triggerWords->insert(triggerWords->end(), words.begin(), words.end());
          }
          words.clear();
        }
      });
    }
  }
  if (recs.empty()) return result;
  const auto p = Predict(tf.header->timeFrameId, recs);
  result.records = p.records;
  result.predicted = p.predicted;
  result.resets = p.resets;
  if (p.predicted > 0) MakeScPairs(tf, tf.header->timeFrameId & nda::format::kFrameNumberMask);
  for (auto& rt : fRecordTimes) {
    if (!rt.predicted) continue;
    fBases.push_back(rt.baseNs);
    // t(SC) - base in [lo, hi]; both relative to the time frame
    const double lo = rt.baseNs + fConfig.gateLoNs, hi = rt.baseNs + fConfig.gateHiNs;
    const auto it = std::lower_bound(fScPairs.begin(), fScPairs.end(), lo);
    rt.coincident = it != fScPairs.end() && *it <= hi;
    if (rt.coincident) ++result.coincidences;
  }
  result.scPairs = static_cast<int>(fScPairs.size());
  result.pass = result.coincidences > 0;
  return result;
}

}  // namespace e88filter
