#include "E16ScFilter.hh"

#include <algorithm>
#include <cmath>

#include "format/TdcWord.hh"

namespace e88filter {

namespace {

constexpr double kFrameNs = 65536 * 8.0;  // one heartbeat frame

long SignedFrameDiff(std::uint32_t frame, std::uint32_t reference) {
  long d = static_cast<long>(nda::format::FrameDistance(reference, frame));
  if (d >= (1L << 23)) d -= (1L << 24);
  return d;
}

// Two-ended pairs as in the online analyzer: each side-0 edge takes the nearest unused side-1 edge within `window`.
// Appends the mean time of every pair to `means`. Both inputs are sorted by this function.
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

bool E16ScFilter::Configure(const nda::e88::DetectorDef& def, const nda::e88::ChannelMap& map, const E16ScConfig& config,
                            std::string& error) {
  if (!(config.scPairNs > 0)) {
    error = "the SC pair window must be positive";
    return false;
  }
  if (!(config.tdcLsbNs > 0)) {
    error = "the TDC LSB must be positive";
    return false;
  }
  if (config.coincidenceLoNs > config.coincidenceHiNs) {
    error = "the E16-SC coincidence window has its low edge above its high edge";
    return false;
  }
  fConfig = config;
  fWords = nda::format::WordStream{};
  if (config.b2ttDataType >= 0) fWords.AddRecordType(static_cast<std::uint8_t>(config.b2ttDataType));
  const int accept = def.Find(config.acceptDetector, config.acceptModule, config.acceptLayer);
  const std::string acceptName =
      config.acceptDetector + " module " + std::to_string(config.acceptModule) + ", layer " + std::to_string(config.acceptLayer);
  if (accept < 0) {
    error = "the detector definition has no plane " + acceptName + " for the E16 trigger accept";
    return false;
  }
  // SC counters: every segment of every SC plane with two sides.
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
  fScChannels = fAcceptChannels = 0;
  for (const auto& c : map.channels) {
    const auto address = nda::e88::ChannelMap::Address(c.femId, c.channel);
    if (c.plane == accept) {
      fChannels[address] = Slot{-1, 0};
      ++fAcceptChannels;
      continue;
    }
    const int first = firstCounter[c.plane];
    if (first < 0 || c.side > 1) continue;
    fChannels[address] = Slot{first + c.segment, c.side};
    ++fScChannels;
  }
  if (fAcceptChannels == 0) {
    error = "the channel map has no channel of the E16 trigger accept (" + acceptName + ")";
    return false;
  }
  if (fScChannels == 0) {
    error = "the channel map has no channel of the SC planes";
    return false;
  }
  for (auto& side : fTimes) side.assign(fScCounters, {});
  fTouched.clear();
  return true;
}

E16ScResult E16ScFilter::Judge(const nda::format::TimeFrameView& tf) {
  E16ScResult result;
  for (int c : fTouched) {
    fTimes[0][c].clear();
    fTimes[1][c].clear();
  }
  fTouched.clear();
  fAccepts.clear();
  fScPairs.clear();
  const std::uint32_t tfFrame = tf.header->timeFrameId & nda::format::kFrameNumberMask;
  for (const auto& stf : tf.subFrames) {
    const auto kind = nda::format::KindOfFemType(stf.header->femType);
    if (kind != nda::format::TdcKind::kHighResolution) continue;  // SC and the accept are read by HR-TDC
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
        const double t = frameStart + hit.tdc * fConfig.tdcLsbNs;
        if (s.counter < 0) {
          fAccepts.push_back(t);
          return;
        }
        if (fTimes[0][s.counter].empty() && fTimes[1][s.counter].empty()) fTouched.push_back(s.counter);
        fTimes[s.side][s.counter].push_back(t);
        ++result.leading;
      });
    }
  }
  std::sort(fAccepts.begin(), fAccepts.end());
  result.accepts = static_cast<int>(fAccepts.size());
  for (int c : fTouched) {
    auto& a = fTimes[0][c];
    auto& b = fTimes[1][c];
    if (a.empty() || b.empty()) continue;
    MakePairs(a, b, fConfig.scPairNs, fScPairs);
  }
  std::sort(fScPairs.begin(), fScPairs.end());
  result.scPairs = static_cast<int>(fScPairs.size());
  if (fAccepts.empty() || fScPairs.empty()) return result;
  for (double a : fAccepts) {
    // t(SC) - t(accept) in [lo, hi]  <=>  t(SC) in [a + lo, a + hi]
    const auto it = std::lower_bound(fScPairs.begin(), fScPairs.end(), a + fConfig.coincidenceLoNs);
    if (it != fScPairs.end() && *it <= a + fConfig.coincidenceHiNs) ++result.coincidences;
  }
  result.pass = result.coincidences > 0;
  return result;
}

}  // namespace e88filter
