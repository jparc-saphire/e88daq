// e88-sc-filter-device: FairMQ device of the filters (--kind sc: SC coincidence filter with the unbiased prescale,
// default; --kind prescale: plain prescale, one time frame out of N, no parameters).
//
// Receives time frames (for example from the "dqm" output of the TimeFrameBuilder), keeps those in which one SC
// counter has a leading edge on the up and on the down side within the pair window, and those chosen by the
// unbiased prescale, and sends the kept time frames unchanged (the same multipart message) to its output channel,
// for example to a second FileSink. The decision is the one of the file version (core/ScFilterRun).
//
// The run number comes from the NestDAQ run information (property run_number, set by the DAQ service plugin, as
// for the FileSink); the parameters are read for that run at every RUN. For each run the device writes
// <marks-dir>/run<NNNNNN>_<sc|ps>.marks.tsv (reasons of every kept time frame) and run<NNNNNN>_<sc|ps>.summary.json.
//
// The device must never hold up the main data stream: on the "dqm" output the TimeFrameBuilder sends only when
// this device can take the time frame, and skips it otherwise. If the parameters cannot be read, the device logs
// the error, sends nothing for that run and records the error in the summary.
#include <fairmq/runDevice.h>

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include "RunSettings.hh"
#include "ScFilterRun.hh"

namespace bpo = boost::program_options;

namespace {

struct OptionKey {
  static constexpr const char* InputChannelName = "in-chan-name";
  static constexpr const char* OutputChannelName = "out-chan-name";
  static constexpr const char* RunNumber = "run_number";
  static constexpr const char* Kind = "kind";
  static constexpr const char* MarksDir = "marks-dir";
  static constexpr const char* Prescale = "prescale";
  static constexpr const char* PrescaleOffset = "prescale-offset";
  static constexpr const char* Window = "window";
  static constexpr const char* TdcLsb = "tdc-lsb-ns";
  static constexpr const char* Modules = "sc-modules";
  static constexpr const char* TriggerSegments = "trigger-segments";
  static constexpr const char* MrpcWindow = "mrpc-window";
  static constexpr const char* ScMrpcWindow = "sc-mrpc-window";
  static constexpr const char* E16ScWindow = "e16-sc-window";
  static constexpr const char* B2ttSlope = "b2tt-slope";
  static constexpr const char* B2ttRecords = "b2tt-records";
  static constexpr const char* B2ttScGate = "b2tt-sc-gate";
  static constexpr const char* B2ttResetGap = "b2tt-reset-gap-s";
  static constexpr const char* B2ttResetPerSpill = "b2tt-reset-per-spill";
  static constexpr const char* B2ttTriggerType = "b2tt-trigger-type";
  static constexpr const char* B2ttDriftBlocks = "b2tt-drift-blocks";
  static constexpr const char* B2ttJump = "b2tt-jump-ns";
  static constexpr const char* WindowB2tt = "window-b2tt";
  static constexpr const char* WindowRecord = "window-record";
  static constexpr const char* WindowScMrpc = "window-sc-mrpc";
  static constexpr const char* WindowTrailing = "window-trailing";
  static constexpr const char* Param = "e88-param";
  static constexpr const char* DetectorDef = "e88-detector-def";
  static constexpr const char* ChannelMap = "e88-channel-map";
  static constexpr const char* Settings = "e88-settings";
  static constexpr const char* AllowUnassigned = "e88-allow-unassigned";
  static constexpr const char* RunSettingsFile = "run-settings";
  static constexpr const char* Suffix = "suffix";
};

std::string RunStem(std::uint64_t run, const std::string& suffix) {
  char b[64];
  std::snprintf(b, sizeof(b), "run%06llu_%s", static_cast<unsigned long long>(run), suffix.c_str());
  return b;
}

class ScFilterDevice : public fair::mq::Device {
 protected:
  void InitTask() override {
    fIn = fConfig->GetProperty<std::string>(OptionKey::InputChannelName);
    fOut = fConfig->GetProperty<std::string>(OptionKey::OutputChannelName);
    fMarksDir = fConfig->GetProperty<std::string>(OptionKey::MarksDir);
    if (fMarksDir.empty()) throw std::runtime_error("--marks-dir is required");
    fOptions = e88filter::ScFilterOptions{};
    if (!e88filter::ParseKind(fConfig->GetProperty<std::string>(OptionKey::Kind), fOptions.kind))
      throw std::runtime_error("--kind must be sc, sc-mrpc, sc-mrpc-pairs, e16-sc, b2tt-sc, b2tt-sc-qa, b2tt-sc-win, trigger or prescale");
    fOptions.prescale = std::stoull(fConfig->GetProperty<std::string>(OptionKey::Prescale));
    fOptions.prescaleOffset = std::stoull(fConfig->GetProperty<std::string>(OptionKey::PrescaleOffset));
    if (fOptions.prescale == 0) throw std::runtime_error("--prescale N (N >= 1) is required: an unbiased prescale is always mixed in");
    fOptions.windowNs = std::stod(fConfig->GetProperty<std::string>(OptionKey::Window));
    fOptions.tdcLsbNs = std::stod(fConfig->GetProperty<std::string>(OptionKey::TdcLsb));
    std::stringstream ss(fConfig->GetProperty<std::string>(OptionKey::Modules));
    for (std::string m; std::getline(ss, m, ',');)
      if (!m.empty()) fOptions.modules.push_back(std::stoi(m));
    fOptions.mrpcWindowNs = std::stod(fConfig->GetProperty<std::string>(OptionKey::MrpcWindow));
    {
      const std::string v = fConfig->GetProperty<std::string>(OptionKey::ScMrpcWindow);
      if (!v.empty()) {
        const auto comma = v.find(',');
        if (comma == std::string::npos) throw std::runtime_error("--sc-mrpc-window needs LO,HI");
        fOptions.scMrpcLoNs = std::stod(v.substr(0, comma));
        fOptions.scMrpcHiNs = std::stod(v.substr(comma + 1));
        fOptions.haveScMrpcWindow = true;
      }
    }
    {
      const std::string v = fConfig->GetProperty<std::string>(OptionKey::E16ScWindow);
      if (!v.empty()) {
        const auto comma = v.find(',');
        if (comma == std::string::npos) throw std::runtime_error("--e16-sc-window needs LO,HI");
        fOptions.e16ScLoNs = std::stod(v.substr(0, comma));
        fOptions.e16ScHiNs = std::stod(v.substr(comma + 1));
        fOptions.haveE16ScWindow = true;
      }
    }
    fOptions.b2ttSlope = std::stod(fConfig->GetProperty<std::string>(OptionKey::B2ttSlope));
    fOptions.b2ttRecords = std::stoi(fConfig->GetProperty<std::string>(OptionKey::B2ttRecords));
    {
      const std::string v = fConfig->GetProperty<std::string>(OptionKey::B2ttScGate);
      if (!v.empty()) {
        const auto comma = v.find(',');
        if (comma == std::string::npos) throw std::runtime_error("--b2tt-sc-gate needs LO,HI");
        fOptions.b2ttGateLoNs = std::stod(v.substr(0, comma));
        fOptions.b2ttGateHiNs = std::stod(v.substr(comma + 1));
        fOptions.haveB2ttGate = true;
      }
    }
    {
      const auto pair = [&](const char* key, bool& have, double& lo, double& hi) {
        const std::string v = fConfig->GetProperty<std::string>(key);
        if (v.empty()) return;
        const auto comma = v.find(',');
        if (comma == std::string::npos) throw std::runtime_error(std::string("--") + key + " needs LO,HI");
        lo = std::stod(v.substr(0, comma));
        hi = std::stod(v.substr(comma + 1));
        have = true;
      };
      pair(OptionKey::WindowB2tt, fOptions.haveWinB2tt, fOptions.winB2ttLoNs, fOptions.winB2ttHiNs);
      pair(OptionKey::WindowRecord, fOptions.haveWinRecord, fOptions.winRecordLoNs, fOptions.winRecordHiNs);
      pair(OptionKey::WindowScMrpc, fOptions.haveWinScMrpc, fOptions.winScMrpcLoNs, fOptions.winScMrpcHiNs);
      fOptions.winTrailingNs = std::stod(fConfig->GetProperty<std::string>(OptionKey::WindowTrailing));
    }
    fOptions.b2ttResetGapS = std::stod(fConfig->GetProperty<std::string>(OptionKey::B2ttResetGap));
    fOptions.b2ttResetPerSpill = fConfig->GetProperty<bool>(OptionKey::B2ttResetPerSpill);
    fOptions.b2ttTriggerType = std::stoi(fConfig->GetProperty<std::string>(OptionKey::B2ttTriggerType));
    fOptions.b2ttDriftBlocks = std::stoi(fConfig->GetProperty<std::string>(OptionKey::B2ttDriftBlocks));
    fOptions.b2ttJumpNs = std::stod(fConfig->GetProperty<std::string>(OptionKey::B2ttJump));
    std::stringstream ts(fConfig->GetProperty<std::string>(OptionKey::TriggerSegments));
    for (std::string m; std::getline(ts, m, ',');)
      if (!m.empty()) fOptions.triggerSegments.push_back(std::stoi(m));
    fOptions.param.index = fConfig->GetProperty<std::string>(OptionKey::Param);
    fOptions.param.detectorDef = fConfig->GetProperty<std::string>(OptionKey::DetectorDef);
    fOptions.param.channelMap = fConfig->GetProperty<std::string>(OptionKey::ChannelMap);
    fOptions.param.settings = fConfig->GetProperty<std::string>(OptionKey::Settings);
    fOptions.param.allowUnassigned = fConfig->GetProperty<bool>(OptionKey::AllowUnassigned);
    fRunSettingsPath = fConfig->GetProperty<std::string>(OptionKey::RunSettingsFile);
    // The marks and summary names keep one suffix for the whole session (the side-output FileSink is started with it),
    // also when the kind is changed between runs; the summary records the kind of each run.
    fSuffix = fConfig->GetProperty<std::string>(OptionKey::Suffix);
    if (fSuffix.empty()) fSuffix = e88filter::KindSuffix(fOptions.kind);
    LOG(info) << "e88-sc-filter: kind " << e88filter::KindName(fOptions.kind) << ", prescale " << fOptions.prescale << " offset " << fOptions.prescaleOffset
              << ", marks in " << fMarksDir;
  }

  void PreRun() override {
    fRun = 0;
    if (fConfig->Count(OptionKey::RunNumber)) fRun = std::stoull(fConfig->GetProperty<std::string>(OptionKey::RunNumber));
    fStem = fMarksDir + "/" + RunStem(fRun, fSuffix);
    fSendFailed = 0;
    std::string error;
    // Settings of this run: the ones given at the start, overridden by the run settings file when there is one.
    fRunOptions = fOptions;
    fRunKind = e88filter::KindName(fOptions.kind);
    e88filter::RunSettings settings{e88filter::KindToken(fOptions.kind), fOptions.prescale};
    bool settingsOk = true;
    if (!fRunSettingsPath.empty()) {
      settingsOk = e88filter::ReadRunSettings(fRunSettingsPath, settings, error);
      if (settingsOk) LOG(info) << "e88-sc-filter: run settings " << fRunSettingsPath << ": kind " << settings.kind << ", prescale " << settings.prescale;
    }
    if (!settingsOk) {
      fActive = false;
    } else if (settings.kind == "off") {
      fActive = false;
      fRunKind = "off";
      error = "filter off in this run (run settings)";
    } else {
      e88filter::ParseKind(settings.kind, fRunOptions.kind);
      fRunOptions.prescale = settings.prescale;
      fRunKind = e88filter::KindName(fRunOptions.kind);
      fActive = fFilter.Begin(fRunOptions, fRun, fStem + ".marks.tsv", error);
    }
    fError = fActive ? "" : error;
    if (!fActive) {
      if (fRunKind == "off") LOG(info) << "e88-sc-filter: run " << fRun << ": " << error << "; nothing is sent in this run";
      else LOG(error) << "e88-sc-filter: run " << fRun << ": " << error << "; nothing is sent in this run";
      return;
    }
    for (std::size_t i = 0; i < fFilter.Params().files.size(); ++i)
      LOG(info) << "e88-sc-filter: " << fFilter.Params().files[i].first << " " << fFilter.Params().files[i].second
                << " sha256 " << fFilter.Params().sha256[i];
    for (const auto& w : fFilter.Params().warnings) LOG(warn) << "e88-sc-filter: " << w;
    LOG(info) << "e88-sc-filter: run " << fRun << " started";
  }

  bool ConditionalRun() override {
    fair::mq::Parts parts;
    if (Receive(parts, fIn, 0, 200) <= 0) return true;  // timeout in ms
    if (!fActive) {
      ++fReceivedInactive;
      return true;
    }
    // The parts are the time frame header, the sub time frame headers and the heartbeat frames in file order.
    std::size_t size = 0;
    for (const auto& part : parts) size += part->GetSize();
    fBuffer.resize((size + 7) / 8);
    auto* out = reinterpret_cast<std::uint8_t*>(fBuffer.data());
    for (const auto& part : parts) {
      std::memcpy(out, part->GetData(), part->GetSize());
      out += part->GetSize();
    }
    const auto* frame = reinterpret_cast<const std::uint8_t*>(fBuffer.data());
    const bool failed = fFilter.WriteFailed();
    const bool keep = fFilter.Process(frame, size);
    if (!failed && fFilter.WriteFailed()) LOG(error) << "e88-sc-filter: timing write failed for " << fStem;
    if (!keep) return true;
    std::size_t outSize = size;
    const std::uint8_t* kept = fFilter.Output(frame, outSize);
    if (kept != frame) {  // sc-mrpc-pairs: send the rewritten time frame as one message
      fair::mq::Parts rewritten;
      auto msg = NewMessage(outSize);
      std::memcpy(msg->GetData(), kept, outSize);
      rewritten.AddPart(std::move(msg));
      parts = std::move(rewritten);
    }
    while (Send(parts, fOut, 0, 1000) < 0) {  // timeout in ms
      if (NewStatePending()) {
        ++fSendFailed;
        break;
      }
    }
    return true;
  }

  void PostRun() override {
    const std::string summaryPath = fStem + ".summary.json";
    std::string summary;
    if (fActive) {
      summary = fFilter.End({{"device", "true"}, {"send_failed", std::to_string(fSendFailed)}});
      if (fFilter.WriteFailed()) LOG(error) << "e88-sc-filter: marks or timing write failed for " << fStem;
      const auto& c = fFilter.Counts();
      LOG(info) << "e88-sc-filter: run " << fRun << ": received " << c.received << ", kept " << c.kept << " (sc "
                << c.scPass << ", prescaled " << c.prescaled << ", malformed " << c.malformed << "), send failed "
                << fSendFailed;
    } else {
      summary = "{\n  \"filter\": \"" + fRunKind + "\",\n  \"device\": true,\n  \"run_number\": " + std::to_string(fRun) +
                ",\n  \"error\": " + e88filter::JsonString(fError) + ",\n  \"received\": " +
                std::to_string(fReceivedInactive) + ",\n  \"kept\": 0\n}\n";
    }
    std::ifstream exists(summaryPath);
    if (exists.good()) {
      LOG(error) << "e88-sc-filter: " << summaryPath << " exists; summary not written";
    } else {
      std::ofstream(summaryPath) << summary;
    }
    fActive = false;
    fReceivedInactive = 0;
  }

 private:
  std::string fIn, fOut, fMarksDir, fStem, fError, fRunSettingsPath, fSuffix, fRunKind;
  e88filter::ScFilterOptions fOptions, fRunOptions;
  e88filter::ScFilterRun fFilter;
  std::vector<std::uint64_t> fBuffer;
  std::uint64_t fRun = 0, fSendFailed = 0, fReceivedInactive = 0;
  bool fActive = false;
};

}  // namespace

void addCustomOptions(bpo::options_description& options) {
  options.add_options()
    (OptionKey::InputChannelName, bpo::value<std::string>()->default_value("in"), "Name of the input channel")
    (OptionKey::OutputChannelName, bpo::value<std::string>()->default_value("out"), "Name of the output channel")
    (OptionKey::RunNumber, bpo::value<std::string>(), "Run number (given by the DAQ service plugin)")
    (OptionKey::Kind, bpo::value<std::string>()->default_value("sc"),
     "Filter kind, including b2tt-sc-qa for all compatible pairs, whole-frame samples and timing, and b2tt-sc-win for the edges in time windows")
    (OptionKey::MarksDir, bpo::value<std::string>()->default_value(""),
     "Directory of run<NNNNNN>_sc.marks.tsv and run<NNNNNN>_sc.summary.json (required)")
    (OptionKey::Prescale, bpo::value<std::string>()->default_value("0"),
     "Keep one time frame out of N regardless of its content (required, N >= 1)")
    (OptionKey::PrescaleOffset, bpo::value<std::string>()->default_value("0"), "Which of the N (0 <= K < N)")
    (OptionKey::Window, bpo::value<std::string>()->default_value("-1"),
     "Max |t(up) - t(down)| [ns] (default: sc_pair_window of the settings)")
    (OptionKey::TdcLsb, bpo::value<std::string>()->default_value("-1"), "HR-TDC LSB [ns] (default: tdc_lsb_ns of the settings)")
    (OptionKey::Modules, bpo::value<std::string>()->default_value(""),
     "Comma-separated SC modules (default: every SC plane with two sides)")
    (OptionKey::MrpcWindow, bpo::value<std::string>()->default_value("-1"),
     "sc-mrpc: max |t(up) - t(down)| of an MRPC pair [ns] (default: mrpc_pair_window of the settings)")
    (OptionKey::ScMrpcWindow, bpo::value<std::string>()->default_value(""),
     "sc-mrpc: t(MRPC pair) - t(SC pair) in [LO,HI] ns (default: e88sw_mrpc of the settings)")
    (OptionKey::E16ScWindow, bpo::value<std::string>()->default_value(""),
     "e16-sc: t(SC pair) - t(E16 trigger accept) in [LO,HI] ns (default: e16_sc of the settings)")
    (OptionKey::B2ttSlope, bpo::value<std::string>()->default_value("-1"), "b2tt-sc: E88 ns per E16 tick (default: b2tt_slope of the settings)")
    (OptionKey::B2ttRecords, bpo::value<std::string>()->default_value("-1"), "b2tt-sc: records of the sliding lower edge (default: b2tt_records of the settings)")
    (OptionKey::B2ttScGate, bpo::value<std::string>()->default_value(""), "b2tt-sc: t(SC pair) - predicted base in [LO,HI] ns (default: b2tt_sc of the settings)")
    (OptionKey::WindowB2tt, bpo::value<std::string>()->default_value(""), "b2tt-sc-win: window around the base of a predicted record [LO,HI] ns (empty: the default)")
    (OptionKey::WindowRecord, bpo::value<std::string>()->default_value(""), "b2tt-sc-win: window around a record without a prediction [LO,HI] ns (empty: -11000,500)")
    (OptionKey::WindowScMrpc, bpo::value<std::string>()->default_value(""), "b2tt-sc-win: window around the SC pair of an SC-MRPC coincidence [LO,HI] ns (empty: -1000,1000)")
    (OptionKey::WindowTrailing, bpo::value<std::string>()->default_value("-1"), "b2tt-sc-win: trailing edges kept up to this much after a window [ns] (negative: 500)")
    (OptionKey::B2ttResetGap, bpo::value<std::string>()->default_value("60"), "b2tt-sc: restart the calibration after a gap between records longer than this [s]; 0: never")
    (OptionKey::B2ttResetPerSpill, bpo::value<bool>()->default_value(false)->implicit_value(true), "b2tt-sc: restart the calibration at every spill")
    (OptionKey::B2ttTriggerType, bpo::value<std::string>()->default_value("0"), "b2tt-sc: trigger type of the physics triggers")
    (OptionKey::B2ttDriftBlocks, bpo::value<std::string>()->default_value("-1"), "b2tt-sc: blocks of the drift fit of the edge (-1: 8 for b2tt-sc-qa and b2tt-sc-win, 0 otherwise; 0: fixed slope)")
    (OptionKey::B2ttJump, bpo::value<std::string>()->default_value("2000"), "b2tt-sc: a step of the edge larger than this [ns] restarts the drift fit")
    (OptionKey::TriggerSegments, bpo::value<std::string>()->default_value(""),
     "Comma-separated segments of the TRIG plane for --kind trigger (default: every mapped segment)")
    (OptionKey::Param, bpo::value<std::string>()->default_value(""), "E88 parameter index (param_index v1)")
    (OptionKey::DetectorDef, bpo::value<std::string>()->default_value(""), "E88 detector definition, overrides the index")
    (OptionKey::ChannelMap, bpo::value<std::string>()->default_value(""), "E88 channel map, overrides the index")
    (OptionKey::Settings, bpo::value<std::string>()->default_value(""), "E88 settings, overrides the index")
    (OptionKey::AllowUnassigned, bpo::value<bool>()->default_value(false)->implicit_value(true),
     "Skip E88 channel-map rows with '-' in fem_ip and ch instead of failing")
    (OptionKey::RunSettingsFile, bpo::value<std::string>()->default_value(""),
     "File read at every RUN with 'kind sc|sc-mrpc|sc-mrpc-pairs|e16-sc|b2tt-sc|b2tt-sc-qa|b2tt-sc-win|trigger|prescale|off' and 'prescale N' lines (empty: the start options for every run)")
    (OptionKey::Suffix, bpo::value<std::string>()->default_value(""),
     "Suffix of run<NNNNNN>_<suffix>.marks.tsv and .summary.json (default: sc or ps from --kind)");
}

std::unique_ptr<fair::mq::Device> getDevice(fair::mq::ProgOptions& /*config*/) { return std::make_unique<ScFilterDevice>(); }
