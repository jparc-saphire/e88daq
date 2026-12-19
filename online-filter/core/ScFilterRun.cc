#include "ScFilterRun.hh"

#include <sys/stat.h>

#include <cmath>
#include <cstdio>
#include <iomanip>
#include <algorithm>
#include <endian.h>
#include <sstream>

#include "format/NestdaqHeaders.hh"

namespace e88filter {

namespace {

// b2tt-sc-win: first window around the base of a predicted record [ns]: the SC pair of the gate and the E88 trigger, which
// comes 86 to 712 ns before the base (1 and 99%) when E16 triggers on it.
constexpr double kWinB2ttLoNs = -2000;
constexpr double kWinB2ttHiNs = 500;
// At most this many residuals t(T1) - base are kept for the summary.
constexpr std::size_t kMaxResiduals = std::size_t{1} << 21;

// Quantile q of the sorted values.
double Quantile(const std::vector<float>& v, double q) {
  if (v.empty()) return 0;
  const auto i = static_cast<std::size_t>(std::min<double>(v.size() - 1, std::floor(q * (v.size() - 1) + 0.5)));
  return v[i];
}

}  // namespace

std::string JsonString(const std::string& s) {
  std::string o = "\"";
  for (char c : s) {
    if (c == '"' || c == '\\') o += '\\';
    if (static_cast<unsigned char>(c) < 0x20) {
      char b[8];
      std::snprintf(b, sizeof(b), "\\u%04x", c);
      o += b;
    } else {
      o += c;
    }
  }
  return o + "\"";
}

bool ScFilterRun::Begin(const ScFilterOptions& options, std::uint64_t run, const std::string& marksPath,
                        std::string& error) {
  fOptions = options;
  fWriteFailed = false;
  fLastError.clear();
  fTiming.reset();
  const bool qa = IsB2ttQa(options.kind);
  const bool win = options.kind == FilterKind::kB2ttScWin;
  if (qa) {
    // Keep the QA defaults separate from the legacy settings and from other runs.
    if (fOptions.windowNs <= 0) fOptions.windowNs = 10;
    if (fOptions.mrpcWindowNs <= 0) fOptions.mrpcWindowNs = 16;
    if (!fOptions.haveScMrpcWindow) {
      fOptions.haveScMrpcWindow = true;
      fOptions.scMrpcLoNs = -5;
      fOptions.scMrpcHiNs = 20;
    }
    if (fOptions.b2ttRecords <= 0) fOptions.b2ttRecords = 500;
    if (fOptions.b2ttDriftBlocks < 0) fOptions.b2ttDriftBlocks = 8;
    if (!fOptions.haveB2ttGate) {
      // With the drift fit the SC pairs of the E16 triggers make a peak about 50 ns wide at -1060 ns from the base, and the
      // base follows the edge within about 20 ns; with the fixed slope the base lags by up to a few hundred ns.
      fOptions.haveB2ttGate = true;
      fOptions.b2ttGateLoNs = fOptions.b2ttDriftBlocks > 0 ? -1150 : -1500;
      fOptions.b2ttGateHiNs = fOptions.b2ttDriftBlocks > 0 ? -1000 : -950;
    }
  }
  if (fOptions.b2ttDriftBlocks < 0) fOptions.b2ttDriftBlocks = 0;
  if (win) {
    // First values of the windows; the final ones are for the analysis to decide.
    if (!fOptions.haveWinB2tt) {
      fOptions.haveWinB2tt = true;
      fOptions.winB2ttLoNs = kWinB2ttLoNs;
      fOptions.winB2ttHiNs = kWinB2ttHiNs;
    }
    if (!fOptions.haveWinRecord) {
      fOptions.haveWinRecord = true;
      fOptions.winRecordLoNs = -11000;
      fOptions.winRecordHiNs = 500;
    }
    if (!fOptions.haveWinScMrpc) {
      fOptions.haveWinScMrpc = true;
      fOptions.winScMrpcLoNs = -1000;
      fOptions.winScMrpcHiNs = 1000;
    }
    if (fOptions.winTrailingNs < 0) fOptions.winTrailingNs = 500;
    for (const auto& w : {std::make_pair(fOptions.winB2ttLoNs, fOptions.winB2ttHiNs),
                          std::make_pair(fOptions.winRecordLoNs, fOptions.winRecordHiNs),
                          std::make_pair(fOptions.winScMrpcLoNs, fOptions.winScMrpcHiNs)}) {
      if (w.first > w.second) {
        error = "a window of b2tt-sc-win has its low edge above its high edge";
        return false;
      }
    }
  }
  fRun = run;
  fCounts = ScFilterCounts{};
  fMarksPath = marksPath;
  if (!fPrescale.Configure(options.prescale, options.prescaleOffset, error)) return false;
  fParams = Parameters{};
  fConfig = ScPairConfig{};
  fTriggerConfig = TriggerConfig{};
  fScMrpcConfig = ScMrpcConfig{};
  fE16ScConfig = E16ScConfig{};
  fB2ttConfig = B2ttScConfig{};
  if (options.kind == FilterKind::kSc && !BeginSc(options, run, error)) return false;
  if ((options.kind == FilterKind::kScMrpc || options.kind == FilterKind::kScMrpcPairs) && !BeginScMrpc(options, run, error)) return false;
  if (options.kind == FilterKind::kTrigger && !BeginTrigger(options, run, error)) return false;
  if (options.kind == FilterKind::kE16Sc && !BeginE16Sc(options, run, error)) return false;
  if (IsB2tt(options.kind) && !BeginB2ttSc(fOptions, run, error)) return false;
  fT1Plane = fMrClockPlane = -1;
  if (win) {
    fT1Plane = fParams.detectors.Find("TRIG", 0, 0);
    fMrClockPlane = fParams.detectors.Find("TRIG", 0, 2);
    fWindowConfig = WindowPruneConfig{};
    fWindowConfig.tdcLsbNs = fScMrpcConfig.tdcLsbNs;
    fWindowConfig.b2ttDataType = fScMrpcConfig.b2ttDataType;
    fWindowConfig.trailingNs = fOptions.winTrailingNs;
    for (int p : {fT1Plane, fMrClockPlane})
      if (p >= 0) fWindowConfig.wholePlanes.push_back(p);
    if (!fWindow.Configure(fParams.detectors, fParams.channels, fWindowConfig, error)) return false;
  }
  struct stat st;
  if (::stat(marksPath.c_str(), &st) == 0) {
    error = marksPath + " exists; outputs are never overwritten";
    return false;
  }
  if (qa) {
    const auto path = marksPath + ".timing.bin";
    fTiming.reset(std::fopen(path.c_str(), "wbx"));
    if (!fTiming) {
      error = "cannot create " + path + " exclusively";
      return false;
    }
    const std::uint64_t runLE = htole64(run);
    if (std::fwrite("B2TTQA01", 1, 8, fTiming.get()) != 8 ||
        std::fwrite(&runLE, 8, 1, fTiming.get()) != 1 || std::fflush(fTiming.get()) != 0) {
      error = "cannot write " + path;
      fTiming.reset();
      return false;
    }
  }
  fMarks.open(marksPath);
  if (!fMarks) {
    fTiming.reset();
    error = "cannot create " + marksPath;
    return false;
  }
  fMarks << "# input_index\ttime_frame_id\toutput_index\treasons\tsc_counters\tfirst_module\tfirst_segment\ttrigger_edges\tmrpc_pairs\tsc_mrpc_coincidences\te16_accepts\te16_sc_coincidences\tb2tt_ready\tb2tt_records\tb2tt_coincidences"
         << (win ? "\twindows\twords_in\twords_kept" : "") << "\n";
  return true;
}

bool ScFilterRun::BeginSc(const ScFilterOptions& options, std::uint64_t run, std::string& error) {
  if (!LoadParameters(options.param, run, fParams, error)) return false;
  fConfig = ScPairConfig{};
  fConfig.windowNs = options.windowNs > 0 ? options.windowNs : fParams.settings.Number("sc_pair_window", 0, -1);
  fConfig.tdcLsbNs = options.tdcLsbNs > 0 ? options.tdcLsbNs : fParams.settings.Number("tdc_lsb_ns", 0, -1);
  fConfig.b2ttDataType = static_cast<int>(fParams.settings.Integer("b2tt_data_type", 0, -1));
  fConfig.modules = options.modules;
  if (!fFilter.Configure(fParams.detectors, fParams.channels, fConfig, error)) {
    error += " (window and LSB come from the options or from sc_pair_window and tdc_lsb_ns of the settings)";
    return false;
  }
  return true;
}

bool ScFilterRun::BeginScMrpc(const ScFilterOptions& options, std::uint64_t run, std::string& error) {
  if (!LoadParameters(options.param, run, fParams, error)) return false;
  const auto& st = fParams.settings;
  fScMrpcConfig.scPairNs = options.windowNs > 0 ? options.windowNs : st.Number("sc_pair_window", 0, -1);
  fScMrpcConfig.mrpcPairNs = options.mrpcWindowNs > 0 ? options.mrpcWindowNs : st.Number("mrpc_pair_window", 0, -1);
  fScMrpcConfig.tdcLsbNs = options.tdcLsbNs > 0 ? options.tdcLsbNs : st.Number("tdc_lsb_ns", 0, -1);
  fScMrpcConfig.b2ttDataType = static_cast<int>(st.Integer("b2tt_data_type", 0, -1));
  if (options.haveScMrpcWindow) {
    fScMrpcConfig.coincidenceLoNs = options.scMrpcLoNs;
    fScMrpcConfig.coincidenceHiNs = options.scMrpcHiNs;
  } else if (st.Has("e88sw_mrpc")) {
    fScMrpcConfig.coincidenceLoNs = st.Number("e88sw_mrpc", 0, 0);
    fScMrpcConfig.coincidenceHiNs = st.Number("e88sw_mrpc", 1, 0);
  } else {
    error = "no SC-MRPC coincidence window: give --sc-mrpc-window LO,HI or e88sw_mrpc in the settings";
    return false;
  }
  if (options.kind == FilterKind::kB2ttScQa)
    fScMrpcConfig.allScPairNs = std::max(30.0, fScMrpcConfig.scPairNs);
  if (!fScMrpc.Configure(fParams.detectors, fParams.channels, fScMrpcConfig, error)) {
    error += " (windows and LSB come from the options or from sc_pair_window, mrpc_pair_window, e88sw_mrpc and tdc_lsb_ns of the settings)";
    return false;
  }
  return true;
}

bool ScFilterRun::BeginTrigger(const ScFilterOptions& options, std::uint64_t run, std::string& error) {
  if (!LoadParameters(options.param, run, fParams, error)) return false;
  fTriggerConfig.b2ttDataType = static_cast<int>(fParams.settings.Integer("b2tt_data_type", 0, -1));
  fTriggerConfig.segments = options.triggerSegments;
  return fTrigger.Configure(fParams.detectors, fParams.channels, fTriggerConfig, error);
}

bool ScFilterRun::BeginE16Sc(const ScFilterOptions& options, std::uint64_t run, std::string& error) {
  if (!LoadParameters(options.param, run, fParams, error)) return false;
  const auto& st = fParams.settings;
  fE16ScConfig.scPairNs = options.windowNs > 0 ? options.windowNs : st.Number("sc_pair_window", 0, -1);
  fE16ScConfig.tdcLsbNs = options.tdcLsbNs > 0 ? options.tdcLsbNs : st.Number("tdc_lsb_ns", 0, -1);
  fE16ScConfig.b2ttDataType = static_cast<int>(st.Integer("b2tt_data_type", 0, -1));
  if (options.haveE16ScWindow) {
    fE16ScConfig.coincidenceLoNs = options.e16ScLoNs;
    fE16ScConfig.coincidenceHiNs = options.e16ScHiNs;
  } else if (st.Has("e16_sc")) {
    fE16ScConfig.coincidenceLoNs = st.Number("e16_sc", 0, 0);
    fE16ScConfig.coincidenceHiNs = st.Number("e16_sc", 1, 0);
  } else {
    error = "no E16-SC coincidence window: give --e16-sc-window LO,HI or e16_sc in the settings";
    return false;
  }
  if (!fE16Sc.Configure(fParams.detectors, fParams.channels, fE16ScConfig, error)) {
    error += " (windows and LSB come from the options or from sc_pair_window, e16_sc and tdc_lsb_ns of the settings)";
    return false;
  }
  return true;
}

bool ScFilterRun::BeginB2ttSc(const ScFilterOptions& options, std::uint64_t run, std::string& error) {
  if (!BeginScMrpc(options, run, error)) {
    error += " (b2tt-sc decides as sc-mrpc-pairs until its calibration is ready)";
    return false;
  }
  const auto& st = fParams.settings;
  fB2ttConfig.slopeNsPerTick = options.b2ttSlope > 0 ? options.b2ttSlope : st.Number("b2tt_slope", 0, -1);
  fB2ttConfig.records = options.b2ttRecords > 0 ? options.b2ttRecords : static_cast<int>(st.Integer("b2tt_records", 0, -1));
  if (options.haveB2ttGate) {
    fB2ttConfig.gateLoNs = options.b2ttGateLoNs;
    fB2ttConfig.gateHiNs = options.b2ttGateHiNs;
  } else if (st.Has("b2tt_sc")) {
    fB2ttConfig.gateLoNs = st.Number("b2tt_sc", 0, 0);
    fB2ttConfig.gateHiNs = st.Number("b2tt_sc", 1, 0);
  } else {
    error = "no B2TT-SC gate: give --b2tt-sc-gate LO,HI or b2tt_sc in the settings";
    return false;
  }
  fB2ttConfig.resetGapNs = options.b2ttResetGapS * 1e9;
  fB2ttConfig.resetPerSpill = options.b2ttResetPerSpill;
  fB2ttConfig.triggerType = options.b2ttTriggerType;
  fB2ttConfig.scPairNs = fScMrpcConfig.scPairNs;
  fB2ttConfig.tdcLsbNs = fScMrpcConfig.tdcLsbNs;
  fB2ttConfig.b2ttDataType = fScMrpcConfig.b2ttDataType;
  fB2ttConfig.driftBlocks = options.b2ttDriftBlocks;
  fB2ttConfig.jumpNs = options.b2ttJumpNs;
  if (!fB2tt.Configure(fParams.detectors, fParams.channels, fB2ttConfig, error)) {
    error += " (slope, records and gate come from --b2tt-slope, --b2tt-records, --b2tt-sc-gate or b2tt_slope, b2tt_records, b2tt_sc of the settings)";
    return false;
  }
  return true;
}

// The sc-mrpc-pairs decision of one parsed time frame (fView): the reason and the pruned copy when it passes.
void ScFilterRun::JudgeScMrpc(const std::uint8_t* data, ScMrpcResult& m, std::string& reasons, bool whole) {
  m = fScMrpc.Judge(fView);
  fCounts.scLeading += m.leading;
  fCounts.scPairsSeen += m.scPairs;
  fCounts.mrpcPairsSeen += m.mrpcPairs;
  if (!m.pass) return;
  ++fCounts.scMrpcPass;
  reasons = "sc-mrpc";
  if (whole || (fOptions.kind != FilterKind::kScMrpcPairs && !IsB2tt(fOptions.kind))) return;
  PruneScMrpc(data);
}

// The copy of the parsed time frame (fView) without the SC and MRPC hits that have no partner on the other side.
void ScFilterRun::PruneScMrpc(const std::uint8_t* data) {
  ScMrpcPruneResult pr;
  fScMrpc.Prune(fView, data, fPruned, pr);
  fUsePruned = true;
  ++fCounts.prunedFrames;
  fCounts.pruned.leadingKept += pr.leadingKept;
  fCounts.pruned.leadingDropped += pr.leadingDropped;
  fCounts.pruned.trailingKept += pr.trailingKept;
  fCounts.pruned.trailingDropped += pr.trailingDropped;
  fCounts.pairSizesRewritten += pr.sizesRewritten;
}

// The copy of the parsed time frame (fView) with the edges in the windows of its records and of its SC-MRPC coincidences.
void ScFilterRun::PruneWindows(const std::uint8_t* data, bool b2ttPass, bool scMrpcPass) {
  fWindows.clear();
  if (b2ttPass || scMrpcPass) {
    for (const auto& r : fB2tt.RecordTimes()) {
      if (r.predicted)
        fWindows.emplace_back(r.baseNs + fOptions.winB2ttLoNs, r.baseNs + fOptions.winB2ttHiNs);
      else
        fWindows.emplace_back(r.recordNs + fOptions.winRecordLoNs, r.recordNs + fOptions.winRecordHiNs);
    }
  }
  if (scMrpcPass)
    for (double t : fScMrpc.CoincidenceTimes()) fWindows.emplace_back(t + fOptions.winScMrpcLoNs, t + fOptions.winScMrpcHiNs);
  fWindow.Prune(fView, data, fWindows, fPruned, fLastWindow);
  fUsePruned = true;
  auto& s = fCounts.windowed;
  ++fCounts.windowedFrames;
  s.windows += fLastWindow.windows;
  s.wordsIn += fLastWindow.wordsIn;
  s.wordsOut += fLastWindow.wordsOut;
  s.leadingKept += fLastWindow.leadingKept;
  s.leadingDropped += fLastWindow.leadingDropped;
  s.trailingKept += fLastWindow.trailingKept;
  s.trailingDropped += fLastWindow.trailingDropped;
  s.wholeEdges += fLastWindow.wholeEdges;
  s.sizesRewritten += fLastWindow.sizesRewritten;
}

// t(T1) - base of the predicted records of the parsed time frame, for the nearest T1 within winT1SearchNs.
void ScFilterRun::AddT1Residuals() {
  if (fT1Plane < 0) return;
  bool any = false;
  for (const auto& r : fB2tt.RecordTimes()) any = any || r.predicted;
  if (!any) return;
  fWindow.LeadingTimes(fView, fT1Plane, fT1Times);
  if (fT1Times.empty()) return;
  for (const auto& r : fB2tt.RecordTimes()) {
    if (!r.predicted) continue;
    const auto it = std::lower_bound(fT1Times.begin(), fT1Times.end(), r.baseNs);
    double best = 0;
    bool found = false;
    for (auto j : {it, it == fT1Times.begin() ? it : it - 1}) {
      if (j == fT1Times.end()) continue;
      const double d = *j - r.baseNs;
      if (std::fabs(d) <= fOptions.winT1SearchNs && (!found || std::fabs(d) < std::fabs(best))) {
        best = d;
        found = true;
      }
    }
    if (found && fCounts.t1Residuals.size() < kMaxResiduals) fCounts.t1Residuals.push_back(static_cast<float>(best));
  }
}

// One entry per input, including rejected frames. Each v2 trigger occupies five words.
void ScFilterRun::WriteTiming(std::uint32_t tfId, std::size_t size, std::size_t output, unsigned flags) {
  const auto records = fTriggerWords.size() / 5;
  const std::uint32_t header[] = {htole32(tfId), htole32(size), htole32(output),
                                  htole32((static_cast<std::uint32_t>(records) << 8) | flags)};
  for (auto& word : fTriggerWords) word = htole64(word);
  if (size > UINT32_MAX || records > 0xffffff ||
      std::fwrite(header, sizeof header, 1, fTiming.get()) != 1 ||
      (!fTriggerWords.empty() && std::fwrite(fTriggerWords.data(), 8, fTriggerWords.size(), fTiming.get()) != fTriggerWords.size()))
    fWriteFailed = true;
}

bool ScFilterRun::Process(const std::uint8_t* data, std::size_t size) {
  const std::uint64_t index = fCounts.received++;
  fCounts.bytesIn += size;
  std::string reasons;
  fUsePruned = false;
  ScPairResult r;
  TriggerResult t;
  ScMrpcResult m;
  E16ScResult e;
  B2ttScResult b;
  std::uint32_t tfId = 0;
  if (size >= sizeof(::TimeFrame::Header)) tfId = reinterpret_cast<const ::TimeFrame::Header*>(data)->timeFrameId;
  const bool qa = IsB2ttQa(fOptions.kind);
  const bool win = fOptions.kind == FilterKind::kB2ttScWin;
  fLastWindow = WindowPruneResult{};
  const bool sample = qa ? fPrescale.SelectFrame(fRun, tfId) : fPrescale.Select(index);
  if (qa) fTriggerWords.clear();  // malformed frames must not reuse the preceding records
  if (fOptions.kind == FilterKind::kPrescale) {
    // The content is not read: a plain prescale keeps whatever it selects.
  } else if (fOptions.kind == FilterKind::kScMrpc || fOptions.kind == FilterKind::kScMrpcPairs) {
    if (!nda::format::ParseTimeFrame(data, size, fView, fLastError)) {
      ++fCounts.malformed;
      reasons = "malformed";  // never drop what cannot be judged
    } else {
      m = fScMrpc.Judge(fView);
      fCounts.scLeading += m.leading;
      fCounts.scPairsSeen += m.scPairs;
      fCounts.mrpcPairsSeen += m.mrpcPairs;
      r.counters = m.scPairs;  // the marks column sc_counters holds the SC pairs for this kind
      if (m.pass) {
        ++fCounts.scMrpcPass;
        reasons = "sc-mrpc";
        if (fOptions.kind == FilterKind::kScMrpcPairs) PruneScMrpc(data);
      }
    }
  } else if (IsB2tt(fOptions.kind)) {
    if (!nda::format::ParseTimeFrame(data, size, fView, fLastError)) {
      ++fCounts.malformed;
      reasons = "malformed";  // never drop what cannot be judged
    } else {
      b = fB2tt.Judge(fView, qa ? &fTriggerWords : nullptr);  // every time frame: its records keep the calibration going
      fCounts.b2ttRecords += b.records;
      fCounts.b2ttPredicted += b.predicted;
      fCounts.b2ttCoincidences += b.coincidences;
      r.counters = b.scPairs;
      if (b.readyAtStart) {
        ++fCounts.b2ttReadyFrames;
        if (b.pass) {
          ++fCounts.b2ttPass;
          reasons = "b2tt-sc";
          if (!win && (!qa || !sample)) PruneScMrpc(data);
        }
      } else {
        ++fCounts.b2ttWarmupFrames;
        JudgeScMrpc(data, m, reasons, win || (qa && sample));
        r.counters = m.scPairs;
      }
      if (win) AddT1Residuals();
    }
  } else if (fOptions.kind == FilterKind::kE16Sc) {
    if (!nda::format::ParseTimeFrame(data, size, fView, fLastError)) {
      ++fCounts.malformed;
      reasons = "malformed";  // never drop what cannot be judged
    } else {
      e = fE16Sc.Judge(fView);
      fCounts.scLeading += e.leading;
      fCounts.scPairsSeen += e.scPairs;
      fCounts.e16Accepts += e.accepts;
      fCounts.e16ScCoincidences += e.coincidences;
      r.counters = e.scPairs;  // the marks column sc_counters holds the SC pairs for this kind
      if (e.pass) {
        ++fCounts.e16ScPass;
        reasons = "e16-sc";
      }
    }
  } else if (fOptions.kind == FilterKind::kTrigger) {
    if (!nda::format::ParseTimeFrame(data, size, fView, fLastError)) {
      ++fCounts.malformed;
      reasons = "malformed";  // never drop what cannot be judged
    } else {
      t = fTrigger.Judge(fView);
      fCounts.triggerEdges += t.edges;
      if (t.pass) {
        ++fCounts.triggerPass;
        reasons = "trigger";
      }
    }
  } else if (!nda::format::ParseTimeFrame(data, size, fView, fLastError)) {
    ++fCounts.malformed;
    reasons = "malformed";  // never drop what cannot be judged
  } else {
    r = fFilter.Judge(fView);
    fCounts.scLeading += r.leading;
    if (r.pass) {
      ++fCounts.scPass;
      ++fCounts.passByFirstModule[r.module];
      reasons = "sc";
    }
  }
  if (sample) {
    ++fCounts.prescaled;
    if (reasons.empty()) ++fCounts.prescaleOnly;
    reasons += reasons.empty() ? "prescale" : ",prescale";
  }
  const bool parsed = IsB2tt(fOptions.kind) && reasons.rfind("malformed", 0) != 0;
  if (win && parsed && !reasons.empty() && !sample) PruneWindows(data, b.readyAtStart && b.pass, m.pass);
  if (qa && !fWriteFailed) {
    const auto output = reasons.empty() ? 0 : (fUsePruned ? fPruned.size() : size);
    const unsigned flags = sample | (b.readyAtStart << 1) | (b.pass << 2) | (m.pass << 3) |
                           ((reasons.find("malformed") == 0) << 4) | (fUsePruned << 5);
    WriteTiming(tfId, size, output, flags);
  }
  if (reasons.empty()) return false;
  fMarks << index << '\t' << tfId << '\t' << fCounts.kept << '\t' << reasons << '\t' << r.counters << '\t' << r.module
         << '\t' << r.segment << '\t' << t.edges << '\t' << m.mrpcPairs << '\t' << m.coincidences << '\t' << e.accepts << '\t' << e.coincidences << '\t' << (b.readyAtStart ? 1 : 0) << '\t' << b.records << '\t' << b.coincidences;
  if (win) {
    std::uint64_t words = fLastWindow.wordsIn;
    if (!fUsePruned && parsed)
      for (const auto& stf : fView.subFrames)
        for (const auto& hbf : stf.frames) words += hbf.nWords;
    fMarks << '\t' << fLastWindow.windows << '\t' << words << '\t' << (fUsePruned ? fLastWindow.wordsOut : words);
  }
  fMarks << '\n';
  ++fCounts.kept;
  fCounts.b2ttRecordsKept += b.records;
  fCounts.bytesOut += fUsePruned ? fPruned.size() : size;
  return true;
}

std::string ScFilterRun::End(const std::vector<std::pair<std::string, std::string>>& extra) {
  fMarks.close();
  if (!fMarks) fWriteFailed = true;
  if (fTiming && std::fclose(fTiming.release()) != 0) fWriteFailed = true;
  const auto& c = fCounts;
  std::ostringstream js;
  js << "{\n  \"filter\": \"" << KindName(fOptions.kind) << "\",\n  \"run_number\": " << fRun << ",\n  \"run_series\": "
     << JsonString(fParams.runSeries) << ",\n  \"marks\": " << JsonString(fMarksPath) << ",\n  \"parameters\": [";
  for (std::size_t i = 0; i < fParams.files.size(); ++i)
    js << (i ? ", " : "") << "{\"kind\": " << JsonString(fParams.files[i].first) << ", \"path\": "
       << JsonString(fParams.files[i].second) << ", \"sha256\": " << JsonString(fParams.sha256[i]) << "}";
  js << "]";
  if (fWriteFailed) js << ",\n  \"error\": \"marks or timing write failed\"";
  if (IsB2ttQa(fOptions.kind))
    js << std::setprecision(17) << ",\n  \"timing\": " << JsonString(fMarksPath + ".timing.bin")
       << ",\n  \"prescale_method\": \"splitmix64-run-tf-v1\"";
  if (fOptions.kind == FilterKind::kB2ttScQa)
    js << ",\n  \"all_pairs\": true,\n  \"sc_storage_ns\": " << fScMrpcConfig.allScPairNs;
  if (fOptions.kind == FilterKind::kSc)
    js << ",\n  \"window_ns\": " << fConfig.windowNs << ",\n  \"tdc_lsb_ns\": " << fConfig.tdcLsbNs
     << ",\n  \"b2tt_data_type\": " << fConfig.b2ttDataType << ",\n  \"sc_counters\": " << fFilter.Counters().size()
     << ",\n  \"sc_channels\": " << fFilter.ChannelsUsed();
  if (IsB2tt(fOptions.kind))
    js << ",\n  \"b2tt_slope_ns_per_tick\": " << fB2ttConfig.slopeNsPerTick << ",\n  \"b2tt_records\": " << fB2ttConfig.records
       << ",\n  \"b2tt_sc_gate_ns\": [" << fB2ttConfig.gateLoNs << ", " << fB2ttConfig.gateHiNs << "],\n  \"b2tt_reset_gap_s\": "
       << fB2ttConfig.resetGapNs * 1e-9 << ",\n  \"b2tt_reset_per_spill\": " << (fB2ttConfig.resetPerSpill ? "true" : "false")
       << ",\n  \"b2tt_trigger_type\": " << fB2ttConfig.triggerType << ",\n  \"b2tt_ready_frames\": " << c.b2ttReadyFrames
       << ",\n  \"b2tt_warmup_frames\": " << c.b2ttWarmupFrames << ",\n  \"b2tt_pass\": " << c.b2ttPass
       << ",\n  \"b2tt_trigger_records\": " << c.b2ttRecords << ",\n  \"b2tt_predicted\": " << c.b2ttPredicted
       << ",\n  \"b2tt_coincidences\": " << c.b2ttCoincidences << ",\n  \"b2tt_resets\": " << fB2tt.Resets()
       << ",\n  \"b2tt_drift_blocks\": " << fB2ttConfig.driftBlocks << ",\n  \"b2tt_jump_ns\": " << fB2ttConfig.jumpNs
       << ",\n  \"b2tt_drift_ns_per_s\": " << fB2tt.Drift() * 1e9 / fB2ttConfig.slopeNsPerTick
       << ",\n  \"b2tt_jumps\": " << fB2tt.Jumps() << ",\n  \"b2tt_records_kept\": " << c.b2ttRecordsKept
       << ",\n  \"b2tt_records_kept_fraction\": "
       << (c.b2ttRecords ? static_cast<double>(c.b2ttRecordsKept) / static_cast<double>(c.b2ttRecords) : 0.0);
  if (fOptions.kind == FilterKind::kScMrpc || fOptions.kind == FilterKind::kScMrpcPairs || IsB2tt(fOptions.kind))
    js << ",\n  \"sc_pair_window_ns\": " << fScMrpcConfig.scPairNs << ",\n  \"mrpc_pair_window_ns\": "
       << fScMrpcConfig.mrpcPairNs << ",\n  \"sc_mrpc_window_ns\": [" << fScMrpcConfig.coincidenceLoNs << ", "
       << fScMrpcConfig.coincidenceHiNs << "],\n  \"tdc_lsb_ns\": " << fScMrpcConfig.tdcLsbNs
       << ",\n  \"b2tt_data_type\": " << fScMrpcConfig.b2ttDataType << ",\n  \"sc_counters\": " << fScMrpc.ScCounters()
       << ",\n  \"mrpc_counters\": " << fScMrpc.MrpcCounters() << ",\n  \"sc_mrpc_channels\": " << fScMrpc.ChannelsUsed();
  if (fOptions.kind == FilterKind::kB2ttScWin) {
    const auto& w = c.windowed;
    auto res = c.t1Residuals;
    std::sort(res.begin(), res.end());
    double sum = 0, sum2 = 0;
    for (float x : res) {
      sum += x;
      sum2 += static_cast<double>(x) * x;
    }
    const double n = static_cast<double>(res.size());
    const double mean = res.empty() ? 0 : sum / n, rms = res.empty() ? 0 : std::sqrt(std::max(0.0, sum2 / n - mean * mean));
    js << ",\n  \"window_b2tt_ns\": [" << fOptions.winB2ttLoNs << ", " << fOptions.winB2ttHiNs << "],\n  \"window_record_ns\": ["
       << fOptions.winRecordLoNs << ", " << fOptions.winRecordHiNs << "],\n  \"window_sc_mrpc_ns\": [" << fOptions.winScMrpcLoNs
       << ", " << fOptions.winScMrpcHiNs << "],\n  \"window_trailing_ns\": " << fOptions.winTrailingNs
       << ",\n  \"window_whole_planes\": [" << (fT1Plane >= 0 ? "\"TRIG 0 0\"" : "")
       << (fT1Plane >= 0 && fMrClockPlane >= 0 ? ", " : "") << (fMrClockPlane >= 0 ? "\"TRIG 0 2\"" : "")
       << "],\n  \"window_whole_channels\": " << fWindow.WholeChannels() << ",\n  \"windowed_frames\": " << c.windowedFrames
       << ",\n  \"windows\": " << w.windows << ",\n  \"windowed_words_in\": " << w.wordsIn << ",\n  \"windowed_words_out\": "
       << w.wordsOut << ",\n  \"windowed_leading_kept\": " << w.leadingKept << ",\n  \"windowed_leading_dropped\": "
       << w.leadingDropped << ",\n  \"windowed_trailing_kept\": " << w.trailingKept << ",\n  \"windowed_trailing_dropped\": "
       << w.trailingDropped << ",\n  \"windowed_whole_edges\": " << w.wholeEdges << ",\n  \"delimiter_sizes_rewritten\": "
       << w.sizesRewritten << std::setprecision(6) << ",\n  \"b2tt_t1_residual_ns\": {\"search\": " << fOptions.winT1SearchNs
       << ", \"n\": " << res.size() << ", \"mean\": " << mean << ", \"rms\": " << rms << ", \"p01\": " << Quantile(res, 0.01)
       << ", \"p05\": " << Quantile(res, 0.05) << ", \"p50\": " << Quantile(res, 0.5) << ", \"p95\": " << Quantile(res, 0.95)
       << ", \"p99\": " << Quantile(res, 0.99) << "}" << std::setprecision(17);
  }
  if (fOptions.kind == FilterKind::kScMrpcPairs || IsB2tt(fOptions.kind))
    js << ",\n  \"pruned_frames\": " << c.prunedFrames << ",\n  \"pruned_leading_kept\": " << c.pruned.leadingKept
       << ",\n  \"pruned_leading_dropped\": " << c.pruned.leadingDropped << ",\n  \"pruned_trailing_kept\": "
       << c.pruned.trailingKept << ",\n  \"pruned_trailing_dropped\": " << c.pruned.trailingDropped
       << ",\n  \"pruned_sizes_rewritten\": " << c.pairSizesRewritten;
  if (fOptions.kind == FilterKind::kE16Sc)
    js << ",\n  \"sc_pair_window_ns\": " << fE16ScConfig.scPairNs << ",\n  \"e16_sc_window_ns\": [" << fE16ScConfig.coincidenceLoNs
       << ", " << fE16ScConfig.coincidenceHiNs << "],\n  \"tdc_lsb_ns\": " << fE16ScConfig.tdcLsbNs << ",\n  \"b2tt_data_type\": "
       << fE16ScConfig.b2ttDataType << ",\n  \"accept_plane\": " << JsonString(fE16ScConfig.acceptDetector + " " + std::to_string(fE16ScConfig.acceptModule) + " " + std::to_string(fE16ScConfig.acceptLayer))
       << ",\n  \"accept_channels\": " << fE16Sc.AcceptChannels() << ",\n  \"sc_counters\": " << fE16Sc.ScCounters()
       << ",\n  \"sc_channels\": " << fE16Sc.ScChannels() << ",\n  \"e16_sc_pass\": " << c.e16ScPass
       << ",\n  \"e16_accepts\": " << c.e16Accepts << ",\n  \"e16_sc_coincidences\": " << c.e16ScCoincidences;
  if (fOptions.kind == FilterKind::kTrigger) {
    js << ",\n  \"trigger_channels\": " << fTrigger.ChannelsUsed() << ",\n  \"trigger_segments\": [";
    for (std::size_t i = 0; i < fTriggerConfig.segments.size(); ++i) js << (i ? ", " : "") << fTriggerConfig.segments[i];
    js << "]";
  }
  js << ",\n  \"prescale_factor\": " << fPrescale.Factor()
     << ",\n  \"prescale_offset\": " << fPrescale.Offset();
  for (const auto& [k, v] : extra) js << ",\n  " << JsonString(k) << ": " << v;
  js << ",\n  \"received\": " << c.received << ",\n  \"kept\": " << c.kept << ",\n  \"sc_pass\": " << c.scPass
     << ",\n  \"sc_pass_by_first_module\": {";
  bool first = true;
  for (const auto& [m, n] : c.passByFirstModule) {
    js << (first ? "" : ", ") << "\"" << m << "\": " << n;
    first = false;
  }
  js << "},\n  \"prescaled\": " << c.prescaled << ",\n  \"prescale_only\": " << c.prescaleOnly
     << ",\n  \"sc_mrpc_pass\": " << c.scMrpcPass << ",\n  \"sc_pairs\": " << c.scPairsSeen
     << ",\n  \"mrpc_pairs\": " << c.mrpcPairsSeen << ",\n  \"trigger_pass\": " << c.triggerPass << ",\n  \"trigger_leading_edges\": " << c.triggerEdges
     << ",\n  \"malformed_kept\": " << c.malformed << ",\n  \"sc_leading_edges\": " << c.scLeading
     << ",\n  \"bytes_in\": " << c.bytesIn << ",\n  \"bytes_out\": " << c.bytesOut << "\n}\n";
  return js.str();
}

}  // namespace e88filter
