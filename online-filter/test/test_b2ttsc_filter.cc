// Unit test of the B2TT-timed SC filter and of the run with kind b2tt-sc, on time frames built in memory.
// Detector definition: SC module 0 and MRPC module 0, 4 segments x 2 sides each, on one front-end module. SC segment s: up on
// ch 2s, down on ch 2s+1; MRPC segment s: up on ch 20+2s, down on ch 21+2s. Each time frame is one heartbeat frame; the B2TT
// records (type 0x2b, version 2) are in the same frame. The E16 time stamp is the E88 time / 8 (slope 8 ns per tick), so a
// record made `lag` ns after its trigger at T has r = lag, and with a lower edge of 0 the predicted base is T.
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <string>
#include <vector>

#include "B2ttScFilter.hh"
#include "Builder.hh"
#include "RunSettings.hh"
#include "ScFilterRun.hh"

using namespace ndatest;

namespace {

constexpr std::uint32_t kFem = 0xc0000210;  // 192.0.2.16
constexpr double kLsb = 1.0 / 1024;
constexpr std::uint32_t kTicksPerNs = 1024;
constexpr double kFrameNs = 524288;

void WriteParams(nda::e88::DetectorDef& def, nda::e88::ChannelMap& map) {
  std::ofstream("bt_det.txt") << "#! format detector_def v1\nSC 0 0 4 2 LT\nMRPC 0 0 4 2 LT\n";
  std::ofstream m("bt_map.txt");
  m << "#! format channel_map v1\n#! valid_runs 0 999999\n";
  for (int s = 0; s < 4; ++s)
    for (int side = 0; side < 2; ++side) {
      m << "192.0.2.16 " << 2 * s + side << " SC 0 0 " << s << " " << side << " SC-" << s << (side ? "D" : "U") << "\n";
      m << "192.0.2.16 " << 20 + 2 * s + side << " MRPC 0 0 " << s << " " << side << " RPC-" << s << (side ? "D" : "U") << "\n";
    }
  m.close();
  std::string error;
  CHECK(nda::e88::ReadDetectorDef("bt_det.txt", def, error));
  CHECK(nda::e88::ReadChannelMap("bt_map.txt", def, map, error));
}

struct Edge {
  std::uint32_t ch;
  double tNs;
};
struct Trig {
  double tNs;    // trigger time in the frame
  double lagNs;  // record made this much later (in the same frame)
  int spill = 1;
  int type = 0;
};

// A B2TT trigger record v2 for a trigger at absolute E88 time `trigAbs` made at `recAbs`.
std::vector<std::uint64_t> Record(double trigAbs, double recAbs, int spill, int type, std::uint32_t seq) {
  const std::uint64_t ts = static_cast<std::uint64_t>(trigAbs / 8);
  const auto frame = static_cast<std::uint32_t>(recAbs / kFrameNs);
  const auto count = static_cast<std::uint32_t>((recAbs - frame * kFrameNs) / 8);
  const std::uint64_t h = (std::uint64_t{0x2b} << 58) | (std::uint64_t{2} << 54) | (std::uint64_t{1} << 50) |
                          (std::uint64_t{5} << 44) | (std::uint64_t{seq} << 12);
  const std::uint64_t w1 = (std::uint64_t(type & 0xF) << 28) | (1u << 22) | (1u << 21) | (1u << 20) | (1u << 19) | (1u << 18);
  const std::uint64_t w2 = (std::uint64_t(spill & 0xFFFF) << 48) | (std::uint64_t{seq} << 16);
  const std::uint64_t w3 = ((ts & 0xFFFFFFFFFFFFull) << 16) | (count & 0xFFFF);
  const std::uint64_t w4 = (std::uint64_t(frame & 0xFFFFFF) << 40) | seq;
  return {h, w1, w2, w3, w4};
}

std::vector<std::uint64_t> Frame(std::uint32_t frameId, const std::vector<Edge>& edges, const std::vector<Trig>& trigs) {
  static std::uint32_t seq = 0;
  std::vector<std::uint64_t> a;
  for (const auto& e : edges) a.push_back(Leading(e.ch, 100, static_cast<std::uint32_t>(e.tNs * kTicksPerNs)));
  for (const auto& t : trigs) {
    const double base = frameId * kFrameNs;
    const auto r = Record(base + t.tNs, base + t.tNs + t.lagNs, t.spill, t.type, ++seq);
    a.insert(a.end(), r.begin(), r.end());
  }
  a.push_back(Delimiter1(frameId));
  a.push_back(Delimiter2(0, 0));
  return BuildTimeFrame(frameId, {Stf{kFem, ::SubTimeFrame::TDC64H, 0, -1, {a}}});
}

e88filter::B2ttScResult Judge(e88filter::B2ttScFilter& f, const std::vector<std::uint64_t>& tf) {
  nda::format::TimeFrameView view;
  std::string error;
  CHECK(nda::format::ParseTimeFrame(reinterpret_cast<const std::uint8_t*>(tf.data()), Bytes(tf), view, error));
  return f.Judge(view);
}

std::vector<Edge> ScPair(int s, double t) { return {{std::uint32_t(2 * s), t - 5}, {std::uint32_t(2 * s + 1), t + 5}}; }
std::vector<Edge> MrpcPair(int s, double t) { return {{std::uint32_t(20 + 2 * s), t - 5}, {std::uint32_t(21 + 2 * s), t + 5}}; }
std::vector<Edge> Cat(std::vector<Edge> a, const std::vector<Edge>& b) {
  a.insert(a.end(), b.begin(), b.end());
  return a;
}

e88filter::B2ttScConfig Config() {
  e88filter::B2ttScConfig c;
  c.slopeNsPerTick = 8;
  c.records = 3;
  c.gateLoNs = -1100;  // the SC pair 1050 ns before the trigger
  c.gateHiNs = -1000;
  c.resetGapNs = 5e6;  // 5 ms, about 10 frames
  c.scPairNs = 50;
  c.tdcLsbNs = kLsb;
  c.b2ttDataType = 0x2b;
  return c;
}

}  // namespace

int main() {
  nda::e88::DetectorDef def;
  nda::e88::ChannelMap map;
  WriteParams(def, map);
  std::string error;
  {
    e88filter::B2ttScFilter f;
    CHECK(f.Configure(def, map, Config(), error));
    CHECK(!f.Ready());
    // Three records calibrate (lags 0, 400, 900: lower edge 0); the B2TT words are not read as SC hits.
    auto r = Judge(f, Frame(100, ScPair(1, 10000 - 1050), {{10000, 0}, {50000, 400}, {90000, 900}}));
    CHECK(!r.readyAtStart && r.records == 3 && r.predicted == 0 && !r.pass);
    CHECK(f.Ready());
    // Ready: a record (lag 300) with its SC pair 1050 ns before the trigger passes; the base is the trigger time.
    r = Judge(f, Frame(101, ScPair(2, 5000 - 1050), {{5000, 300}}));
    CHECK(r.readyAtStart && r.records == 1 && r.predicted == 1 && r.coincidences == 1 && r.pass && r.scPairs == 1);
    CHECK(f.Bases().size() == 1 && f.Bases()[0] > 4999 && f.Bases()[0] < 5001);
    // Its lag of 300 ns is now in the window of the last three records (400, 900, 300); the records below have lag 0, which
    // brings the lower edge back to 0. The SC pair outside the gate, near the gate edges, and an SC pair without a record.
    CHECK(!Judge(f, Frame(102, ScPair(2, 5000 - 1500), {{5000, 0}})).pass);
    CHECK(Judge(f, Frame(103, ScPair(2, 5000 - 1099.5), {{5000, 0}})).pass);   // 0.5 ns inside the edges
    CHECK(Judge(f, Frame(104, ScPair(2, 5000 - 1000.5), {{5000, 0}})).pass);
    CHECK(!Judge(f, Frame(105, ScPair(2, 5000 - 999.5), {{5000, 0}})).pass);  // 0.5 ns outside
    CHECK(!Judge(f, Frame(105, ScPair(2, 5000 - 1100.5), {{5000, 0}})).pass);
    r = Judge(f, Frame(106, ScPair(2, 5000 - 1050), {}));
    CHECK(!r.pass && r.records == 0 && r.readyAtStart);
    // Only one side of the SC: no pair.
    CHECK(!Judge(f, Frame(107, {{4, 3950}}, {{5000, 0}})).pass);
    // Records of another trigger type are not used.
    r = Judge(f, Frame(108, ScPair(2, 5000 - 1050), {{5000, 0, 1, 2}}));
    CHECK(r.records == 0 && !r.pass);
    // The window slides: after three records with lag 200 the lower edge is 200 and the base 200 ns late.
    Judge(f, Frame(109, {}, {{1000, 200}, {2000, 200}, {3000, 200}}));
    r = Judge(f, Frame(110, ScPair(0, 9000 + 200 - 1050), {{9000, 500}}));
    CHECK(r.pass && f.Bases()[0] > 9199 && f.Bases()[0] < 9201);
    // A gap longer than 5 ms restarts the calibration: the first record after it is not predicted.
    r = Judge(f, Frame(130, ScPair(1, 5000 - 1050), {{5000, 0}}));
    CHECK(r.readyAtStart && r.resets == 1 && r.predicted == 0 && !r.pass && !f.Ready());
    CHECK_EQ(f.Resets(), std::uint64_t{1});
  }
  {  // Drift of the clock ratio: the fixed slope lags behind the edge, the fit through the block minima follows it.
    // Triggers every 100 us at T = (8 + d) * x on the E88 clock; records made 0 to 4900 ns later (lag 0 every 50th).
    auto worst = [&](int blocks, double step, std::uint64_t* jumps) {
      e88filter::B2ttScFilter f;
      auto c = Config();
      c.records = 50;
      c.resetGapNs = 0;
      c.driftBlocks = blocks;
      CHECK(f.Configure(def, map, c, error));
      const double d = 8e-4;  // 1e-4 of the slope: 500 ns over the 5 ms of one window
      double err = 0;
      for (int k = 0; k < 600; ++k) {
        const double x = 12500.0 * k;
        const double trigger = (8 + d) * x + (k >= 300 ? step : 0);
        const double t = trigger + 100.0 * ((k * 7919) % 50);
        e88filter::B2ttRecordIn in;
        in.frame = static_cast<std::uint32_t>(t / 524288.0);
        in.count = static_cast<std::uint16_t>((t - in.frame * 524288.0) / 8);
        in.timestamp = 1000 + static_cast<std::uint64_t>(x);
        const auto p = f.Predict(in.frame, {in});
        CHECK_EQ(p.records, 1);
        const auto& rt = f.RecordTimes()[0];
        // the edge is reached again 300 records after the start and after the step
        if (rt.predicted && ((k >= 250 && k < 300) || k >= 550))
          err = std::max(err, std::fabs(rt.baseNs + in.frame * 524288.0 - trigger));
      }
      if (jumps) *jumps = f.Jumps();
      return err;
    };
    CHECK(worst(0, 0, nullptr) > 400);
    CHECK(worst(4, 0, nullptr) < 16);
    std::uint64_t jumps = 0;
    CHECK(worst(4, 5000, &jumps) < 16);
    CHECK_EQ(jumps, std::uint64_t{1});
  }
  {  // Reset per spill.
    e88filter::B2ttScFilter f;
    auto c = Config();
    c.resetPerSpill = true;
    CHECK(f.Configure(def, map, c, error));
    Judge(f, Frame(200, {}, {{1000, 0, 7}, {2000, 0, 7}, {3000, 0, 7}}));
    CHECK(f.Ready());
    auto r = Judge(f, Frame(201, ScPair(1, 5000 - 1050), {{5000, 0, 8}}));
    CHECK(r.resets == 1 && !r.pass && !f.Ready());
  }
  {  // Configurations that do not allow the filter.
    e88filter::B2ttScFilter g;
    auto bad = Config();
    bad.slopeNsPerTick = 0;
    CHECK(!g.Configure(def, map, bad, error));
    bad = Config();
    bad.records = 0;
    CHECK(!g.Configure(def, map, bad, error));
    bad = Config();
    bad.gateLoNs = 0;
    CHECK(!g.Configure(def, map, bad, error));
    CHECK(error.find("low edge") != std::string::npos);
    bad = Config();
    bad.b2ttDataType = -1;
    CHECK(!g.Configure(def, map, bad, error));
  }

  // A run with kind b2tt-sc: before the calibration it decides as sc-mrpc-pairs, then with the gate; the output is pruned in both cases.
  {
    std::ofstream("bt_set.txt") << "#! format settings v1\ntdc_lsb_ns 0.0009765625\nb2tt_data_type 0x2b\nsc_pair_window 50\n"
                                   "mrpc_pair_window 50\ne88sw_mrpc -50 50\nb2tt_slope 8\nb2tt_records 3\n";
    e88filter::ScFilterOptions o;
    o.kind = e88filter::FilterKind::kB2ttSc;
    o.prescale = 1000;
    o.prescaleOffset = 999;
    o.param.detectorDef = "bt_det.txt";
    o.param.channelMap = "bt_map.txt";
    o.param.settings = "bt_set.txt";
    e88filter::ScFilterRun run;
    std::remove("bt.marks.tsv");
    CHECK(!run.Begin(o, 20, "bt.marks.tsv", error));  // no gate
    CHECK(error.find("no B2TT-SC gate") != std::string::npos);
    std::remove("bt.marks.tsv");
    o.haveB2ttGate = true;
    o.b2ttGateLoNs = -1100;
    o.b2ttGateHiNs = -1000;
    CHECK(run.Begin(o, 20, "bt.marks.tsv", error));
    auto process = [&](const std::vector<std::uint64_t>& tf, std::size_t& outSize) {
      outSize = Bytes(tf);
      const bool k = run.Process(reinterpret_cast<const std::uint8_t*>(tf.data()), Bytes(tf));
      if (k) run.Output(reinterpret_cast<const std::uint8_t*>(tf.data()), outSize);
      return k;
    };
    std::size_t out = 0;
    // Warm-up: an SC pair, an MRPC pair in coincidence and an unpaired SC hit: kept as sc-mrpc, the unpaired hit removed.
    const auto w1 = Frame(300, Cat(Cat(ScPair(0, 2000), MrpcPair(1, 2010)), {{6, 9000}}), {{10000, 0}, {50000, 400}});
    CHECK(process(w1, out));
    CHECK(out < Bytes(w1));
    // Warm-up without an MRPC pair: not kept. Its record completes the calibration.
    CHECK(!process(Frame(301, ScPair(0, 2000), {{60000, 900}}), out));
    // Ready: kept by the gate, with the unpaired SC hit removed; not kept when the SC pair is outside the gate, even with an MRPC pair.
    const auto g1 = Frame(302, Cat(ScPair(2, 5000 - 1050), {{6, 9000}}), {{5000, 300}});
    CHECK(process(g1, out));
    CHECK(out < Bytes(g1));
    // The lowest delay of the last three records is now 300 ns, so the base is 5300.
    const auto g2 = Frame(304, ScPair(2, 5300 - 1050), {{5000, 300}});
    CHECK(process(g2, out));
    CHECK_EQ(out, Bytes(g2));  // nothing to remove
    CHECK(!process(Frame(303, Cat(ScPair(2, 3000), MrpcPair(1, 3010)), {{5000, 300}}), out));
    CHECK_EQ(run.Counts().b2ttWarmupFrames, std::uint64_t{2});
    CHECK_EQ(run.Counts().b2ttReadyFrames, std::uint64_t{3});
    CHECK_EQ(run.Counts().b2ttPass, std::uint64_t{2});
    CHECK_EQ(run.Counts().scMrpcPass, std::uint64_t{1});
    CHECK_EQ(run.Counts().prunedFrames, std::uint64_t{3});
    CHECK_EQ(run.Counts().b2ttRecords, std::uint64_t{6});
    const std::string summary = run.End();
    CHECK(summary.find("\"filter\": \"b2tt_sc\"") != std::string::npos);
    CHECK(summary.find("\"b2tt_sc_gate_ns\": [-1100, -1000]") != std::string::npos);
    CHECK(summary.find("\"b2tt_slope_ns_per_tick\": 8") != std::string::npos);
    CHECK(summary.find("\"b2tt_records\": 3") != std::string::npos);
    CHECK(summary.find("\"b2tt_pass\": 2") != std::string::npos);
    std::ifstream marks("bt.marks.tsv");
    std::string line;
    std::getline(marks, line);
    CHECK(line.find("b2tt_ready") != std::string::npos);
    std::getline(marks, line);
    CHECK(line.find("\tsc-mrpc\t") != std::string::npos);
    std::getline(marks, line);
    CHECK(line.find("\tb2tt-sc\t") != std::string::npos);
    std::remove("bt.marks.tsv");
  }
  {  // QA mode: storage windows do not change the decision or calibration.
    e88filter::ScFilterOptions o;
    CHECK(e88filter::ParseKind("b2tt-sc-qa", o.kind));
    CHECK(std::string(e88filter::KindSuffix(o.kind)) == "b2tt-sc-qa");
    o.param.detectorDef = "bt_det.txt";
    o.param.channelMap = "bt_map.txt";
    o.param.settings = "bt_set.txt";
    o.b2ttRecords = 1;
    o.prescale = 100;
    e88filter::ScFilterRun run;
    const char* marks = "qa.marks.tsv";
    const char* timing = "qa.marks.tsv.timing.bin";
    std::remove(marks);
    std::remove(timing);
    CHECK(run.Begin(o, 20, marks, error));
    auto process = [&](const std::vector<std::uint64_t>& tf, int drop) {
      auto n = Bytes(tf);
      const auto* data = reinterpret_cast<const std::uint8_t*>(tf.data());
      const bool kept = run.Process(data, n);
      CHECK(kept == (drop >= 0));
      if (kept) {
        auto* result = run.Output(data, n);
        CHECK_EQ(n + 8 * drop, Bytes(tf));
        nda::format::TimeFrameView view;
        CHECK(nda::format::ParseTimeFrame(result, n, view, error));
      }
    };
    process(Frame(400, {}, {{5000, 0}}), -1);
    // SC separation 30 is retained alongside the 10 ns decision pair.
    // Two MRPC edges share the same opposite edge at the inclusive boundary.
    process(Frame(401, {{0, 3900}, {1, 3910}, {2, 5000}, {3, 5030},
                        {20, 4000}, {20, 4015}, {21, 4016}, {22, 4020}}, {{5000, 0}}), 1);
    process(Frame(402, {{0, 3900}, {1, 3911}}, {{5000, 0}}), -1);
    CHECK_EQ(run.Counts().b2ttPass, std::uint64_t{1});
    CHECK_EQ(run.Counts().prescaled, std::uint64_t{0});
    const auto summary = run.End();
    CHECK(!run.WriteFailed());
    CHECK(summary.find("\"b2tt_sc_gate_ns\": [-1150, -1000]") != std::string::npos);
    CHECK(summary.find("\"b2tt_drift_blocks\": 8") != std::string::npos);
    CHECK(summary.find("\"b2tt_records_kept\": 1") != std::string::npos);
    CHECK(summary.find("\"sc_storage_ns\": 30") != std::string::npos);
    std::ifstream in(timing, std::ios::binary | std::ios::ate);
    CHECK(in.tellg() == 16 + 3 * (16 + 40));
    in.close();
    std::remove(marks);
    CHECK(!run.Begin(o, 20, marks, error));  // exclusive timing file
    std::remove(timing);
    o.prescale = 1;
    CHECK(run.Begin(o, 20, marks, error));
    process(Frame(400, Cat(Cat(ScPair(0, 2000), MrpcPair(1, 2010)), {{6, 9000}}), {{5000, 0}}), 0);
    process(Frame(401, Cat(ScPair(0, 3900), {{6, 9000}}), {{5000, 0}}), 0);
    process(Frame(402, {}, {}), 0);
    CHECK_EQ(run.Counts().prescaled, std::uint64_t{3});
    CHECK_EQ(run.Counts().prunedFrames, std::uint64_t{0});
    CHECK_EQ(run.Counts().prescaleOnly, std::uint64_t{1});
    run.End();
    std::remove(marks);
    std::remove(timing);
  }
  {  // names of the kind
    e88filter::RunSettings s{"sc", 100};
    std::ofstream("bt_rs.txt") << "kind b2tt-sc\nprescale 50\n";
    CHECK(e88filter::ReadRunSettings("bt_rs.txt", s, error));
    CHECK(s.kind == "b2tt-sc" && s.prescale == 50);
    e88filter::FilterKind fk;
    CHECK(e88filter::ParseKind("b2tt-sc", fk) && fk == e88filter::FilterKind::kB2ttSc);
    CHECK(std::string(e88filter::KindSuffix(fk)) == "b2tt-sc");
    std::ofstream("bt_rs.txt") << "kind b2tt-sc-qa\nprescale 100\n";
    CHECK(e88filter::ReadRunSettings("bt_rs.txt", s, error));
    CHECK(s.kind == "b2tt-sc-qa" && s.prescale == 100);
    std::remove("bt_rs.txt");
  }
  for (const char* f : {"bt_det.txt", "bt_map.txt", "bt_set.txt"}) std::remove(f);
  std::cout << (gFailures ? "test_b2ttsc_filter: FAIL\n" : "test_b2ttsc_filter: PASS\n");
  return gFailures ? 1 : 0;
}
