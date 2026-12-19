#include "WindowPrune.hh"

#include <algorithm>

#include "FrameCopy.hh"
#include "format/TdcWord.hh"

namespace e88filter {

namespace {

constexpr double kFrameNs = 65536 * 8.0;  // one heartbeat frame

long SignedFrameDiff(std::uint32_t frame, std::uint32_t reference) {
  long d = static_cast<long>(nda::format::FrameDistance(reference, frame));
  if (d >= (1L << 23)) d -= (1L << 24);
  return d;
}

// The union of the windows, sorted; `extend` is added to every upper edge.
void Union(const std::vector<std::pair<double, double>>& in, double extend, std::vector<std::pair<double, double>>& out) {
  out.clear();
  for (const auto& w : in)
    if (w.first <= w.second + extend) out.emplace_back(w.first, w.second + extend);
  std::sort(out.begin(), out.end());
  std::size_t n = 0;
  for (const auto& w : out) {
    if (n > 0 && w.first <= out[n - 1].second) {
      out[n - 1].second = std::max(out[n - 1].second, w.second);
    } else {
      out[n++] = w;
    }
  }
  out.resize(n);
}

bool Inside(const std::vector<std::pair<double, double>>& u, double t) {
  auto it = std::upper_bound(u.begin(), u.end(), t, [](double x, const std::pair<double, double>& w) { return x < w.first; });
  return it != u.begin() && t <= (it - 1)->second;
}

// The frame number of the first delimiter of a heartbeat frame.
bool FrameOf(const nda::format::HeartbeatFrameView& hbf, std::uint32_t& frame) {
  for (std::size_t k = hbf.nWords; k-- > 0;) {
    if (nda::format::HeadOf(hbf.words[k]) == nda::format::kHeartbeat1) {
      frame = nda::format::DecodeHeartbeat1(hbf.words[k]).frameNumber;
      return true;
    }
  }
  return false;
}

}  // namespace

bool WindowPrune::Configure(const nda::e88::DetectorDef& def, const nda::e88::ChannelMap& map,
                            const WindowPruneConfig& config, std::string& error) {
  if (!(config.tdcLsbNs > 0)) {
    error = "the TDC LSB must be positive";
    return false;
  }
  if (!(config.trailingNs >= 0)) {
    error = "the trailing margin of the windows must not be negative";
    return false;
  }
  fConfig = config;
  fWords = nda::format::WordStream{};
  if (config.b2ttDataType >= 0) fWords.AddRecordType(static_cast<std::uint8_t>(config.b2ttDataType));
  fWhole.clear();
  fPlaneOf.clear();
  for (const auto& c : map.channels) {
    const auto addr = nda::e88::ChannelMap::Address(c.femId, c.channel);
    fPlaneOf.emplace_back(addr, c.plane);
    if (std::find(config.wholePlanes.begin(), config.wholePlanes.end(), c.plane) != config.wholePlanes.end())
      fWhole.insert(addr);
  }
  std::sort(fPlaneOf.begin(), fPlaneOf.end());
  (void)def;
  return true;
}

void WindowPrune::LeadingTimes(const nda::format::TimeFrameView& tf, int plane, std::vector<double>& out) const {
  out.clear();
  const std::uint32_t tfFrame = tf.header->timeFrameId & nda::format::kFrameNumberMask;
  const auto planeOf = [&](std::uint64_t addr) {
    auto it = std::lower_bound(fPlaneOf.begin(), fPlaneOf.end(), std::make_pair(addr, -1));
    return it != fPlaneOf.end() && it->first == addr ? it->second : -1;
  };
  for (const auto& stf : tf.subFrames) {
    const auto kind = nda::format::KindOfFemType(stf.header->femType);
    if (kind != nda::format::TdcKind::kHighResolution) continue;
    const std::uint32_t fem = stf.header->femId;
    // Skip the modules without a channel of the plane.
    const auto lo = std::lower_bound(fPlaneOf.begin(), fPlaneOf.end(), std::make_pair(std::uint64_t{fem} << 8, -1));
    bool any = false;
    for (auto it = lo; it != fPlaneOf.end() && (it->first >> 8) == fem; ++it) any = any || it->second == plane;
    if (!any) continue;
    for (const auto& hbf : stf.frames) {
      std::uint32_t frame = 0;
      if (!FrameOf(hbf, frame)) continue;
      const double frameStart = static_cast<double>(SignedFrameDiff(frame, tfFrame)) * kFrameNs;
      fWords.ForEach(hbf, [&](std::uint64_t w, nda::format::WordRole role, std::size_t) {
        if (role != nda::format::WordRole::kWord || nda::format::HeadOf(w) != nda::format::kLeading) return;
        const auto hit = nda::format::DecodeTdc(w, kind);
        if (planeOf(nda::e88::ChannelMap::Address(fem, static_cast<int>(hit.channel))) == plane)
          out.push_back(frameStart + hit.tdc * fConfig.tdcLsbNs);
      });
    }
  }
  std::sort(out.begin(), out.end());
}

void WindowPrune::Prune(const nda::format::TimeFrameView& tf, const std::uint8_t* data,
                        const std::vector<std::pair<double, double>>& windows, std::vector<std::uint8_t>& out,
                        WindowPruneResult& result) {
  result = WindowPruneResult{};
  Union(windows, 0, fLead);
  Union(windows, fConfig.trailingNs, fTrail);
  result.windows = fLead.size();
  std::size_t total = 0;
  for (const auto& stf : tf.subFrames)
    for (const auto& hbf : stf.frames) total += hbf.nWords;
  fKeep.assign(total, 1);
  const std::uint32_t tfFrame = tf.header->timeFrameId & nda::format::kFrameNumberMask;
  std::size_t base = 0;
  for (const auto& stf : tf.subFrames) {
    const auto kind = nda::format::KindOfFemType(stf.header->femType);
    const std::uint32_t fem = stf.header->femId;
    for (const auto& hbf : stf.frames) {
      std::uint32_t frame = 0;
      if (kind == nda::format::TdcKind::kHighResolution && FrameOf(hbf, frame)) {
        const double frameStart = static_cast<double>(SignedFrameDiff(frame, tfFrame)) * kFrameNs;
        std::size_t i = 0;
        fWords.ForEach(hbf, [&](std::uint64_t w, nda::format::WordRole role, std::size_t) {
          const std::size_t at = base + i++;
          const auto head = nda::format::HeadOf(w);
          if (role != nda::format::WordRole::kWord || (head != nda::format::kLeading && head != nda::format::kTrailing)) return;
          const auto hit = nda::format::DecodeTdc(w, kind);
          if (fWhole.count(nda::e88::ChannelMap::Address(fem, static_cast<int>(hit.channel)))) {
            ++result.wholeEdges;
            return;
          }
          const double t = frameStart + hit.tdc * fConfig.tdcLsbNs;
          if (head == nda::format::kLeading) {
            fKeep[at] = Inside(fLead, t);
            ++(fKeep[at] ? result.leadingKept : result.leadingDropped);
          } else {
            fKeep[at] = Inside(fTrail, t);
            ++(fKeep[at] ? result.trailingKept : result.trailingDropped);
          }
        });
      }
      base += hbf.nWords;
    }
  }
  FrameCopyResult copied;
  CopyKeptWords(tf, data, fKeep, out, copied);
  result.wordsIn = copied.wordsIn;
  result.wordsOut = copied.wordsOut;
  result.sizesRewritten = copied.sizesRewritten;
}

}  // namespace e88filter
