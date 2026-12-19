#include "ScFilterRun.hh"

#include <sys/stat.h>

#include <cstdio>
#include <iomanip>
#include <algorithm>
#include <endian.h>
#include <sstream>

#include "format/NestdaqHeaders.hh"

namespace e88filter {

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
  const bool qa = options.kind == FilterKind::kB2ttScQa;
  if (qa) {
    // Keep the QA defaults separate from the legacy settings and from other runs.
    if (fOptions.windowNs <= 0) fOptions.windowNs = 10;
    if (fOptions.mrpcWindowNs <= 0) fOptions.mrpcWindowNs = 16;
    if (!fOptions.haveScMrpcWindow) {
      fOptions.haveScMrpcWindow = true;
      fOptions.scMrpcLoNs = -5;
      fOptions.scMrpcHiNs = 20;
    }
    if (!fOptions.haveB2ttGate) {
      fOptions.haveB2ttGate = true;
      fOptions.b2ttGateLoNs = -1500;
      fOptions.b2ttGateHiNs = -950;
    }
    if (fOptions.b2ttRecords <= 0) fOptions.b2ttRecords = 500;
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
  fMarks << "# input_index\ttime_frame_id\toutput_index\treasons\tsc_counters\tfirst_module\tfirst_segment\ttrigger_edges\tmrpc_pairs\tsc_mrpc_coincidences\te16_accepts\te16_sc_coincidences\tb2tt_ready\tb2tt_records\tb2tt_coincidences\n";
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
  const bool qa = fOptions.kind == FilterKind::kB2ttScQa;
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
          if (!qa || !sample) PruneScMrpc(data);
        }
      } else {
        ++fCounts.b2ttWarmupFrames;
        JudgeScMrpc(data, m, reasons, qa && sample);
        r.counters = m.scPairs;
      }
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
  if (qa && !fWriteFailed) {
    const auto output = reasons.empty() ? 0 : (fUsePruned ? fPruned.size() : size);
    const unsigned flags = sample | (b.readyAtStart << 1) | (b.pass << 2) | (m.pass << 3) |
                           ((reasons.find("malformed") == 0) << 4) | (fUsePruned << 5);
    WriteTiming(tfId, size, output, flags);
  }
  if (reasons.empty()) return false;
  fMarks << index << '\t' << tfId << '\t' << fCounts.kept << '\t' << reasons << '\t' << r.counters << '\t' << r.module
         << '\t' << r.segment << '\t' << t.edges << '\t' << m.mrpcPairs << '\t' << m.coincidences << '\t' << e.accepts << '\t' << e.coincidences << '\t' << (b.readyAtStart ? 1 : 0) << '\t' << b.records << '\t' << b.coincidences << '\n';
  ++fCounts.kept;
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
  if (fOptions.kind == FilterKind::kB2ttScQa)
    js << std::setprecision(17) << ",\n  \"timing\": " << JsonString(fMarksPath + ".timing.bin")
       << ",\n  \"prescale_method\": \"splitmix64-run-tf-v1\",\n  \"all_pairs\": true,\n  \"sc_storage_ns\": "
       << fScMrpcConfig.allScPairNs;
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
       << ",\n  \"b2tt_coincidences\": " << c.b2ttCoincidences << ",\n  \"b2tt_resets\": " << fB2tt.Resets();
  if (fOptions.kind == FilterKind::kScMrpc || fOptions.kind == FilterKind::kScMrpcPairs || IsB2tt(fOptions.kind))
    js << ",\n  \"sc_pair_window_ns\": " << fScMrpcConfig.scPairNs << ",\n  \"mrpc_pair_window_ns\": "
       << fScMrpcConfig.mrpcPairNs << ",\n  \"sc_mrpc_window_ns\": [" << fScMrpcConfig.coincidenceLoNs << ", "
       << fScMrpcConfig.coincidenceHiNs << "],\n  \"tdc_lsb_ns\": " << fScMrpcConfig.tdcLsbNs
       << ",\n  \"b2tt_data_type\": " << fScMrpcConfig.b2ttDataType << ",\n  \"sc_counters\": " << fScMrpc.ScCounters()
       << ",\n  \"mrpc_counters\": " << fScMrpc.MrpcCounters() << ",\n  \"sc_mrpc_channels\": " << fScMrpc.ChannelsUsed();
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
