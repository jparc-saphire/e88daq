#include "ScMrpcFilter.hh"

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

// Both sorted lists are scanned twice. Each edge only needs one partner, even at high occupancy.
template <class Hit>
void KeepAll(std::vector<Hit>& a, std::vector<Hit>& b, double window, std::vector<char>& keep) {
  const auto byTime = [](const Hit& x, const Hit& y) { return x.time < y.time; };
  std::sort(a.begin(), a.end(), byTime);
  std::sort(b.begin(), b.end(), byTime);
  const auto mark = [&](const auto& side, const auto& other) {
    auto it = other.begin();
    for (const auto& h : side) {
      while (it != other.end() && it->time < h.time - window) ++it;
      if (it == other.end()) break;
      if (it->time <= h.time + window) keep[h.word] = 1;
    }
  };
  mark(a, b);
  mark(b, a);
}

// The same pairing for hits that carry the index of their word: marks both words of every pair in `keep`.
template <class Hit>
void KeepPairs(std::vector<Hit>& a, std::vector<Hit>& b, double window, std::vector<char>& keep) {
  const auto byTime = [](const Hit& x, const Hit& y) { return x.time < y.time; };
  std::sort(a.begin(), a.end(), byTime);
  std::sort(b.begin(), b.end(), byTime);
  std::vector<char> used(b.size(), 0);
  for (const Hit& ha : a) {
    auto it = std::lower_bound(b.begin(), b.end(), ha.time - window, [](const Hit& h, double t) { return h.time < t; });
    int best = -1;
    double bestDt = 0;
    for (; it != b.end() && it->time <= ha.time + window; ++it) {
      const int j = static_cast<int>(it - b.begin());
      const double dt = ha.time - it->time;
      if (!used[j] && (best < 0 || std::fabs(dt) < std::fabs(bestDt))) {
        best = j;
        bestDt = dt;
      }
    }
    if (best < 0) continue;
    used[best] = 1;
    keep[ha.word] = 1;
    keep[b[best].word] = 1;
  }
}

}  // namespace

bool ScMrpcFilter::Configure(const nda::e88::DetectorDef& def, const nda::e88::ChannelMap& map,
                             const ScMrpcConfig& config, std::string& error) {
  if (!(config.scPairNs > 0) || !(config.mrpcPairNs > 0)) {
    error = "the SC and MRPC pair windows must be positive";
    return false;
  }
  if (!(config.tdcLsbNs > 0)) {
    error = "the TDC LSB must be positive";
    return false;
  }
  if (config.coincidenceLoNs > config.coincidenceHiNs) {
    error = "the SC-MRPC coincidence window has its low edge above its high edge";
    return false;
  }
  fConfig = config;
  fWords = nda::format::WordStream{};
  if (config.b2ttDataType >= 0) fWords.AddRecordType(static_cast<std::uint8_t>(config.b2ttDataType));
  // Counters: every segment of every SC plane with two sides, then every segment of every MRPC plane with two sides.
  std::vector<int> firstCounter(def.planes.size(), -1);
  fCounterGroup.clear();
  for (int group = 0; group < 2; ++group) {
    const char* detector = group == 0 ? "SC" : "MRPC";
    for (std::size_t pi = 0; pi < def.planes.size(); ++pi) {
      const auto& p = def.planes[pi];
      if (p.detector != detector || p.nSides != 2) continue;
      firstCounter[pi] = static_cast<int>(fCounterGroup.size());
      for (int s = 0; s < p.nSegments; ++s) fCounterGroup.push_back(group);
    }
  }
  fScCounters = static_cast<std::size_t>(std::count(fCounterGroup.begin(), fCounterGroup.end(), 0));
  fMrpcCounters = fCounterGroup.size() - fScCounters;
  if (fScCounters == 0) {
    error = "the detector definition has no SC plane with two sides";
    return false;
  }
  if (fMrpcCounters == 0) {
    error = "the detector definition has no MRPC plane with two sides";
    return false;
  }
  fChannels.clear();
  std::size_t scChannels = 0, mrpcChannels = 0;
  for (const auto& c : map.channels) {
    const int first = firstCounter[c.plane];
    if (first < 0 || c.side > 1) continue;
    const int counter = first + c.segment;
    fChannels[nda::e88::ChannelMap::Address(c.femId, c.channel)] = Slot{counter, c.side};
    (fCounterGroup[counter] == 0 ? scChannels : mrpcChannels)++;
  }
  if (scChannels == 0) {
    error = "the channel map has no channel of the SC planes used";
    return false;
  }
  if (mrpcChannels == 0) {
    error = "the channel map has no channel of the MRPC planes used";
    return false;
  }
  for (auto& side : fTimes) side.assign(fCounterGroup.size(), {});
  fTouched.clear();
  return true;
}

ScMrpcResult ScMrpcFilter::Judge(const nda::format::TimeFrameView& tf) {
  ScMrpcResult result;
  for (int c : fTouched) {
    fTimes[0][c].clear();
    fTimes[1][c].clear();
  }
  fTouched.clear();
  const std::uint32_t tfFrame = tf.header->timeFrameId & nda::format::kFrameNumberMask;
  for (const auto& stf : tf.subFrames) {
    const auto kind = nda::format::KindOfFemType(stf.header->femType);
    if (kind != nda::format::TdcKind::kHighResolution) continue;  // SC and MRPC are read by HR-TDC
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
        auto& mine = fTimes[s.side][s.counter];
        if (fTimes[0][s.counter].empty() && fTimes[1][s.counter].empty()) fTouched.push_back(s.counter);
        mine.push_back(frameStart + hit.tdc * fConfig.tdcLsbNs);
        ++result.leading;
      });
    }
  }
  std::vector<double> sc, mrpc;
  for (int c : fTouched) {
    auto& a = fTimes[0][c];
    auto& b = fTimes[1][c];
    if (a.empty() || b.empty()) continue;
    if (fCounterGroup[c] == 0) MakePairs(a, b, fConfig.scPairNs, sc);
    else MakePairs(a, b, fConfig.mrpcPairNs, mrpc);
  }
  result.scPairs = static_cast<int>(sc.size());
  result.mrpcPairs = static_cast<int>(mrpc.size());
  if (sc.empty() || mrpc.empty()) return result;
  std::sort(sc.begin(), sc.end());
  for (double m : mrpc) {
    // t(MRPC) - t(SC) in [lo, hi]  <=>  t(SC) in [t(MRPC) - hi, t(MRPC) - lo]
    const auto it = std::lower_bound(sc.begin(), sc.end(), m - fConfig.coincidenceHiNs);
    if (it != sc.end() && *it <= m - fConfig.coincidenceLoNs) ++result.coincidences;
  }
  result.pass = result.coincidences > 0;
  return result;
}

void ScMrpcFilter::Prune(const nda::format::TimeFrameView& tf, const std::uint8_t* data, std::vector<std::uint8_t>& out,
                         ScMrpcPruneResult& result) {
  result = ScMrpcPruneResult{};
  for (auto& side : fHits) {
    side.resize(fCounterGroup.size());
    for (auto& v : side) v.clear();
  }
  std::size_t total = 0;
  for (const auto& stf : tf.subFrames)
    for (const auto& hbf : stf.frames) total += hbf.nWords;
  fKeep.assign(total, 1);
  const std::uint32_t tfFrame = tf.header->timeFrameId & nda::format::kFrameNumberMask;
  // 1. SC and MRPC leading edges: dropped unless they are in a pair.
  std::size_t base = 0;
  for (const auto& stf : tf.subFrames) {
    const auto kind = nda::format::KindOfFemType(stf.header->femType);
    const std::uint32_t fem = stf.header->femId;
    for (const auto& hbf : stf.frames) {
      std::size_t i = 0;
      if (kind == nda::format::TdcKind::kHighResolution) {
        bool haveFrame = false;
        std::uint32_t frame = 0;
        for (std::size_t k = hbf.nWords; k-- > 0;) {
          if (nda::format::HeadOf(hbf.words[k]) == nda::format::kHeartbeat1) {
            frame = nda::format::DecodeHeartbeat1(hbf.words[k]).frameNumber;
            haveFrame = true;
            break;
          }
        }
        if (haveFrame) {
          const double frameStart = static_cast<double>(SignedFrameDiff(frame, tfFrame)) * kFrameNs;
          fWords.ForEach(hbf, [&](std::uint64_t w, nda::format::WordRole role, std::size_t) {
            const std::size_t at = base + i++;
            if (role != nda::format::WordRole::kWord || nda::format::HeadOf(w) != nda::format::kLeading) return;
            const auto hit = nda::format::DecodeTdc(w, kind);
            const auto it = fChannels.find(nda::e88::ChannelMap::Address(fem, static_cast<int>(hit.channel)));
            if (it == fChannels.end()) return;
            fKeep[at] = 0;
            fHits[it->second.side][it->second.counter].push_back(Hit{frameStart + hit.tdc * fConfig.tdcLsbNs, at});
          });
        }
      }
      base += hbf.nWords;
    }
  }
  for (std::size_t c = 0; c < fCounterGroup.size(); ++c) {
    auto& a = fHits[0][c];
    auto& b = fHits[1][c];
    if (a.empty() || b.empty()) continue;
    if (fConfig.allScPairNs > 0)
      KeepAll(a, b, fCounterGroup[c] == 0 ? fConfig.allScPairNs : fConfig.mrpcPairNs, fKeep);
    else
      KeepPairs(a, b, fCounterGroup[c] == 0 ? fConfig.scPairNs : fConfig.mrpcPairNs, fKeep);
  }
  // 2. Trailing edges of the SC and MRPC channels follow their leading edge. The words of a heartbeat frame are not in time
  // order (the board sends the leading edges of a frame first and the trailing edges after them), so the edges of a
  // channel are put in time order first. A trailing edge belongs to the latest leading edge of its channel before it that
  // has no trailing edge yet and is kept when that leading edge is kept; a trailing edge with no such leading edge in the
  // time frame is dropped. Edges of a heartbeat frame without a heartbeat word cannot be placed in time and are kept.
  base = 0;
  struct Edge {
    double time;
    std::size_t word;
    bool leading;
  };
  for (const auto& stf : tf.subFrames) {
    const auto kind = nda::format::KindOfFemType(stf.header->femType);
    const std::uint32_t fem = stf.header->femId;
    std::unordered_map<std::uint64_t, std::vector<Edge>> edges;
    for (const auto& hbf : stf.frames) {
      std::size_t i = 0;
      if (kind == nda::format::TdcKind::kHighResolution) {
        bool haveFrame = false;
        std::uint32_t frame = 0;
        for (std::size_t k = hbf.nWords; k-- > 0;) {
          if (nda::format::HeadOf(hbf.words[k]) == nda::format::kHeartbeat1) {
            frame = nda::format::DecodeHeartbeat1(hbf.words[k]).frameNumber;
            haveFrame = true;
            break;
          }
        }
        if (haveFrame) {
          const double frameStart = static_cast<double>(SignedFrameDiff(frame, tfFrame)) * kFrameNs;
          fWords.ForEach(hbf, [&](std::uint64_t w, nda::format::WordRole role, std::size_t) {
            const std::size_t at = base + i++;
            const auto head = nda::format::HeadOf(w);
            if (role != nda::format::WordRole::kWord || (head != nda::format::kLeading && head != nda::format::kTrailing)) return;
            const auto hit = nda::format::DecodeTdc(w, kind);
            const auto addr = nda::e88::ChannelMap::Address(fem, static_cast<int>(hit.channel));
            if (fChannels.find(addr) == fChannels.end()) return;
            edges[addr].push_back(Edge{frameStart + hit.tdc * fConfig.tdcLsbNs, at, head == nda::format::kLeading});
          });
        }
      }
      base += hbf.nWords;
    }
    std::vector<std::size_t> open;  // leading edges without a trailing edge yet, latest last
    for (auto& entry : edges) {
      auto& v = entry.second;
      // At the same time a leading edge comes before a trailing edge; equal edges keep the order of the words.
      std::stable_sort(v.begin(), v.end(), [](const Edge& x, const Edge& y) {
        return x.time != y.time ? x.time < y.time : (x.leading && !y.leading);
      });
      open.clear();
      for (const Edge& e : v) {
        if (e.leading) {
          open.push_back(e.word);
          ++(fKeep[e.word] ? result.leadingKept : result.leadingDropped);
        } else if (open.empty()) {
          fKeep[e.word] = 0;
          ++result.trailingDropped;
        } else {
          fKeep[e.word] = fKeep[open.back()];
          open.pop_back();
          ++(fKeep[e.word] ? result.trailingKept : result.trailingDropped);
        }
      }
    }
  }
  // 3. Copy with the kept words; every header length counts the header itself.
  out.clear();
  out.reserve(tf.header->length);
  const auto put = [&](const void* p, std::size_t n) {
    const auto* b = static_cast<const std::uint8_t*>(p);
    out.insert(out.end(), b, b + n);
  };
  put(data, tf.header->hLength);
  base = 0;
  // The view was parsed from `data`, so the layout is known to be consistent; walk it again for the headers.
  std::size_t pos = tf.header->hLength;
  while (pos < tf.header->length) {
    const auto* stf = reinterpret_cast<const ::SubTimeFrame::Header*>(data + pos);
    const std::size_t stfStart = out.size();
    put(stf, stf->hLength);
    std::size_t hpos = pos + stf->hLength;
    const std::size_t stfEnd = pos + stf->length;
    while (hpos < stfEnd) {
      const auto* hbf = reinterpret_cast<const ::HeartbeatFrame::Header*>(data + hpos);
      const std::size_t hbfStart = out.size();
      put(hbf, hbf->hLength);
      const std::size_t n = (hbf->length - hbf->hLength) / 8;
      const auto* words = reinterpret_cast<const std::uint64_t*>(data + hpos + hbf->hLength);
      for (std::size_t k = 0; k < n; ++k)
        if (fKeep[base + k]) put(&words[k], 8);
      reinterpret_cast<::HeartbeatFrame::Header*>(out.data() + hbfStart)->length =
          static_cast<std::uint32_t>(out.size() - hbfStart);
      base += n;
      hpos += hbf->length;
    }
    reinterpret_cast<::SubTimeFrame::Header*>(out.data() + stfStart)->length = static_cast<std::uint32_t>(out.size() - stfStart);
    pos = stfEnd;
  }
  reinterpret_cast<::TimeFrame::Header*>(out.data())->length = static_cast<std::uint32_t>(out.size());
}

}  // namespace e88filter
