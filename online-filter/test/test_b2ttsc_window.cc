// Unit test of the window pruning (WindowPrune, CopyKeptWords) and of the run with kind b2tt-sc-win, on time frames built in
// memory. Detector definition: SC module 0 and MRPC module 0 (4 segments x 2 sides), the E88 trigger (TRIG 0 0), the
// HUL-Trigger ORs (TRIG 0 1) and the MR clock (TRIG 0 2), all on one front-end module. SC segment s: up on ch 2s, down on
// ch 2s+1; MRPC segment s: ch 20+2s and 21+2s; T1 on ch 40, SC-OR on ch 41, MR clock on ch 42. The E16 time stamp is the E88
// time / 8, so with a lower edge of 0 the base of a record is the time of its trigger.
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <set>
#include <string>
#include <tuple>
#include <vector>

#include "Builder.hh"
#include "FrameCopy.hh"
#include "ScFilterRun.hh"
#include "WindowPrune.hh"

using namespace ndatest;

namespace {

constexpr std::uint32_t kFem = 0xc0000210;  // 192.0.2.16
constexpr double kLsb = 1.0 / 1024;
constexpr double kFrameNs = 524288;

void WriteParams(nda::e88::DetectorDef& def, nda::e88::ChannelMap& map) {
  std::ofstream("bw_det.txt") << "#! format detector_def v1\nSC 0 0 4 2 LT\nMRPC 0 0 4 2 LT\nTRIG 0 0 1 1 LT\n"
                                 "TRIG 0 1 2 1 LT\nTRIG 0 2 1 1 LT\n";
  std::ofstream m("bw_map.txt");
  m << "#! format channel_map v1\n#! valid_runs 0 999999\n";
  for (int s = 0; s < 4; ++s)
    for (int side = 0; side < 2; ++side) {
      m << "192.0.2.16 " << 2 * s + side << " SC 0 0 " << s << " " << side << " SC-" << s << (side ? "D" : "U") << "\n";
      m << "192.0.2.16 " << 20 + 2 * s + side << " MRPC 0 0 " << s << " " << side << " RPC-" << s << (side ? "D" : "U") << "\n";
    }
  m << "192.0.2.16 40 TRIG 0 0 0 0 T1\n192.0.2.16 41 TRIG 0 1 0 0 SC-OR\n192.0.2.16 43 TRIG 0 1 1 0 MRPC-OR\n"
       "192.0.2.16 42 TRIG 0 2 0 0 MR-CLK\n";
  m.close();
  std::string error;
  CHECK(nda::e88::ReadDetectorDef("bw_det.txt", def, error));
  CHECK(nda::e88::ReadChannelMap("bw_map.txt", def, map, error));
}

struct Edge {
  std::uint32_t ch;
  double tNs;
  bool leading = true;
};

std::vector<std::uint64_t> Record(double trigAbs, double recAbs, std::uint32_t seq) {
  const std::uint64_t ts = static_cast<std::uint64_t>(trigAbs / 8);
  const auto frame = static_cast<std::uint32_t>(recAbs / kFrameNs);
  const auto count = static_cast<std::uint32_t>((recAbs - frame * kFrameNs) / 8);
  const std::uint64_t h = (std::uint64_t{0x2b} << 58) | (std::uint64_t{2} << 54) | (std::uint64_t{1} << 50) |
                          (std::uint64_t{5} << 44) | (std::uint64_t{seq} << 12);
  const std::uint64_t w1 = (1u << 22) | (1u << 21) | (1u << 20) | (1u << 19) | (1u << 18);
  const std::uint64_t w2 = (std::uint64_t{1} << 48) | (std::uint64_t{seq} << 16);
  const std::uint64_t w3 = ((ts & 0xFFFFFFFFFFFFull) << 16) | (count & 0xFFFF);
  const std::uint64_t w4 = (std::uint64_t(frame & 0xFFFFFF) << 40) | seq;
  return {h, w1, w2, w3, w4};
}

// One heartbeat frame with the edges (leading edges first, as the board sends them), the records of triggers at `trigs`
// (made `lag` ns later) and a delimiter pair whose transferred size counts the data words.
std::vector<std::uint64_t> Frame(std::uint32_t frameId, const std::vector<Edge>& edges,
                                 const std::vector<std::pair<double, double>>& trigs) {
  static std::uint32_t seq = 0;
  std::vector<std::uint64_t> a;
  for (const auto& e : edges)
    if (e.leading) a.push_back(Leading(e.ch, 100, static_cast<std::uint32_t>(e.tNs / kLsb)));
  for (const auto& e : edges)
    if (!e.leading) a.push_back(Trailing(e.ch, static_cast<std::uint32_t>(e.tNs / kLsb)));
  for (const auto& [t, lag] : trigs) {
    const double base = frameId * kFrameNs;
    const auto r = Record(base + t, base + t + lag, ++seq);
    a.insert(a.end(), r.begin(), r.end());
  }
  const auto n = static_cast<std::uint32_t>(a.size());
  a.push_back(Delimiter1(frameId));
  a.push_back(Delimiter2(8 * n, 8 * n + 64));
  return BuildTimeFrame(frameId, {Stf{kFem, ::SubTimeFrame::TDC64H, 0, -1, {a}}});
}

// The edges of a time frame as (channel, leading, time rounded to ns), and a check of the delimiter sizes.
std::set<std::tuple<int, bool, long>> Edges(const std::uint8_t* data, std::size_t size, int& sizeErrors) {
  nda::format::TimeFrameView view;
  std::string error;
  std::set<std::tuple<int, bool, long>> out;
  CHECK(nda::format::ParseTimeFrame(data, size, view, error));
  nda::format::WordStream ws;
  ws.AddRecordType(0x2b);
  for (const auto& stf : view.subFrames)
    for (const auto& hbf : stf.frames) {
      const std::size_t n = hbf.nWords;
      if (n < 2 || nda::format::DecodeHeartbeat2(hbf.words[n - 1]).transferredSize != (n - 2) * 8) ++sizeErrors;
      ws.ForEach(hbf, [&](std::uint64_t w, nda::format::WordRole role, std::size_t) {
        const auto head = nda::format::HeadOf(w);
        if (role != nda::format::WordRole::kWord || (head != nda::format::kLeading && head != nda::format::kTrailing)) return;
        const auto hit = nda::format::DecodeTdc(w, nda::format::TdcKind::kHighResolution);
        out.emplace(static_cast<int>(hit.channel), head == nda::format::kLeading, std::lround(hit.tdc * kLsb));
      });
    }
  return out;
}

std::tuple<int, bool, long> L(int ch, long t) { return {ch, true, t}; }
std::tuple<int, bool, long> T(int ch, long t) { return {ch, false, t}; }

}  // namespace

int main() {
  nda::e88::DetectorDef def;
  nda::e88::ChannelMap map;
  WriteParams(def, map);
  std::string error;
  {  // WindowPrune alone: windows [10000, 12000] and [11000, 13000] (their union), trailing margin 500.
    e88filter::WindowPrune w;
    e88filter::WindowPruneConfig c;
    c.tdcLsbNs = kLsb;
    c.b2ttDataType = 0x2b;
    c.trailingNs = 500;
    c.wholePlanes = {def.Find("TRIG", 0, 0), def.Find("TRIG", 0, 2)};
    CHECK(w.Configure(def, map, c, error));
    CHECK_EQ(w.WholeChannels(), std::size_t{2});
    const auto tf = Frame(10, {{0, 9999}, {0, 10000}, {0, 10050, false},    // before the window; at its edge, with its trailing edge
                               {1, 12900}, {1, 13400, false},                // inside the union, trailing 400 ns after its end
                               {2, 12990}, {2, 13600, false},                // trailing 600 ns after the end: dropped
                               {3, 13001},                                   // after the window
                               {41, 20000},                                  // the HUL-Trigger OR is not whole
                               {40, 400000}, {42, 50}, {42, 100, false}},    // T1 and the MR clock outside the windows
                          {{11000, 3000}});
    const auto* data = reinterpret_cast<const std::uint8_t*>(tf.data());
    nda::format::TimeFrameView view;
    CHECK(nda::format::ParseTimeFrame(data, Bytes(tf), view, error));
    std::vector<std::uint8_t> out;
    e88filter::WindowPruneResult r;
    w.Prune(view, data, {{10000, 12000}, {11000, 13000}}, out, r);
    int sizeErrors = 0;
    const auto kept = Edges(out.data(), out.size(), sizeErrors);
    const std::set<std::tuple<int, bool, long>> want = {L(0, 10000), T(0, 10050), L(1, 12900), T(1, 13400), L(2, 12990),
                                                        L(40, 400000), L(42, 50), T(42, 100)};
    CHECK(kept == want);
    CHECK_EQ(sizeErrors, 0);
    CHECK_EQ(r.windows, std::uint64_t{1});
    CHECK_EQ(r.leadingKept, std::uint64_t{3});
    CHECK_EQ(r.leadingDropped, std::uint64_t{3});
    CHECK_EQ(r.trailingKept, std::uint64_t{2});
    CHECK_EQ(r.trailingDropped, std::uint64_t{1});
    CHECK_EQ(r.wholeEdges, std::uint64_t{3});
    CHECK_EQ(r.sizesRewritten, std::uint64_t{1});
    CHECK_EQ(r.wordsIn - r.wordsOut, std::uint64_t{4});
    // The B2TT record (5 words) and the delimiters are kept.
    CHECK_EQ(out.size(), Bytes(tf) - 4 * 8);
    // T1 times for the residual.
    std::vector<double> t1;
    w.LeadingTimes(view, def.Find("TRIG", 0, 0), t1);
    CHECK(t1.size() == 1 && t1[0] > 399999 && t1[0] < 400001);
    // No window: only the whole channels and the other words remain.
    w.Prune(view, data, {}, out, r);
    CHECK_EQ(r.leadingKept + r.trailingKept, std::uint64_t{0});
    sizeErrors = 0;
    CHECK_EQ(Edges(out.data(), out.size(), sizeErrors).size(), std::size_t{3});
    CHECK_EQ(sizeErrors, 0);
    auto b = c;
    b.trailingNs = -1;
    CHECK(!w.Configure(def, map, b, error));
  }
  {  // CopyKeptWords keeps an existing difference between the transferred size and the words.
    auto tf = Frame(11, {{0, 100}, {1, 200}}, {});
    auto* words = tf.data();
    nda::format::TimeFrameView view;
    CHECK(nda::format::ParseTimeFrame(reinterpret_cast<const std::uint8_t*>(words), Bytes(tf), view, error));
    auto& hb2 = const_cast<std::uint64_t&>(view.subFrames[0].frames[0].words[3]);
    hb2 = Delimiter2(8 * 2 + 16, 0);  // 16 bytes more than the words
    std::vector<char> keep = {1, 0, 1, 1};
    std::vector<std::uint8_t> out;
    e88filter::FrameCopyResult r;
    CopyKeptWords(view, reinterpret_cast<const std::uint8_t*>(words), keep, out, r);
    nda::format::TimeFrameView v2;
    CHECK(nda::format::ParseTimeFrame(out.data(), out.size(), v2, error));
    CHECK_EQ(nda::format::DecodeHeartbeat2(v2.subFrames[0].frames[0].words[2]).transferredSize, std::uint32_t{8 + 16});
    CHECK_EQ(nda::format::DecodeHeartbeat2(v2.subFrames[0].frames[0].words[2]).generatedSize, std::uint32_t{0});
    CHECK_EQ(r.sizesRewritten, std::uint64_t{1});
  }

  std::ofstream("bw_set.txt") << "#! format settings v1\ntdc_lsb_ns 0.0009765625\nb2tt_data_type 0x2b\nsc_pair_window 50\n"
                                 "mrpc_pair_window 50\ne88sw_mrpc -50 50\nb2tt_slope 8\nb2tt_records 3\n";
  e88filter::ScFilterOptions o;
  CHECK(e88filter::ParseKind("b2tt-sc-win", o.kind));
  CHECK(std::string(e88filter::KindSuffix(o.kind)) == "b2tt-sc-win");
  CHECK(e88filter::IsB2tt(o.kind) && e88filter::IsB2ttQa(o.kind));
  o.param.detectorDef = "bw_det.txt";
  o.param.channelMap = "bw_map.txt";
  o.param.settings = "bw_set.txt";
  o.prescale = 1000000;  // the hashed prescale selects none of these frames
  const char* marks = "bw.marks.tsv";
  const char* timing = "bw.marks.tsv.timing.bin";
  {  // The predicted records: the window [base - 2000, base + 500] by default.
    o.b2ttRecords = 1;
    e88filter::ScFilterRun run;
    std::remove(marks);
    std::remove(timing);
    CHECK(run.Begin(o, 30, marks, error));
    auto process = [&](const std::vector<std::uint64_t>& tf, std::set<std::tuple<int, bool, long>>* kept) {
      auto n = Bytes(tf);
      const auto* data = reinterpret_cast<const std::uint8_t*>(tf.data());
      const bool k = run.Process(data, n);
      if (k && kept) {
        int sizeErrors = 0;
        *kept = Edges(run.Output(data, n), n, sizeErrors);
        CHECK_EQ(sizeErrors, 0);
      }
      return k;
    };
    // Calibration: one record with lag 0 (warm-up, not kept).
    CHECK(!process(Frame(500, {}, {{5000, 0}}), nullptr));
    // A trigger at 100000 with its SC pair 1100 ns before (in the gate [-1150, -1000]); record made 2000 ns later.
    std::set<std::tuple<int, bool, long>> kept;
    CHECK(process(Frame(501, {{0, 98895}, {1, 98905}, {0, 98930, false}, {1, 98940, false},  // the SC pair
                              {20, 99500},                                                  // inside the window
                              {21, 101400}, {21, 101600, false},                            // after it
                              {2, 300000},                                                  // far away
                              {40, 100015}, {40, 400000}, {42, 10}},                        // T1 and MR clock
                         {{100000, 2000}}),
                  &kept));
    const std::set<std::tuple<int, bool, long>> want = {L(0, 98895), L(1, 98905), T(0, 98930), T(1, 98940),
                                                        L(20, 99500), L(40, 100015), L(40, 400000), L(42, 10)};
    CHECK(kept == want);
    // Same selection as b2tt-sc-qa: an SC pair outside the gate is not kept.
    CHECK(!process(Frame(502, {{0, 98000}, {1, 98010}}, {{100000, 2000}}), nullptr));
    CHECK_EQ(run.Counts().b2ttPass, std::uint64_t{1});
    CHECK_EQ(run.Counts().windowedFrames, std::uint64_t{1});
    CHECK_EQ(run.Counts().t1Residuals.size(), std::size_t{1});  // frame 501 (no T1 in frame 502)
    const auto summary = run.End();
    CHECK(!run.WriteFailed());
    CHECK(summary.find("\"filter\": \"b2tt_sc_win\"") != std::string::npos);
    CHECK(summary.find("\"window_b2tt_ns\": [-2000, 500]") != std::string::npos);
    CHECK(summary.find("\"window_record_ns\": [-11000, 500]") != std::string::npos);
    CHECK(summary.find("\"window_sc_mrpc_ns\": [-1000, 1000]") != std::string::npos);
    CHECK(summary.find("\"window_trailing_ns\": 500") != std::string::npos);
    CHECK(summary.find("\"window_whole_planes\": [\"TRIG 0 0\", \"TRIG 0 2\"]") != std::string::npos);
    CHECK(summary.find("\"timing\": ") != std::string::npos);
    CHECK(summary.find("\"all_pairs\"") == std::string::npos);
    CHECK(summary.find("\"b2tt_t1_residual_ns\": {\"search\": 5000, \"n\": 1, \"mean\": 15,") != std::string::npos);
    std::ifstream in(marks);
    std::string line;
    std::getline(in, line);
    CHECK(line.find("\twindows\twords_in\twords_kept") != std::string::npos);
    std::getline(in, line);
    CHECK(line.find("\tb2tt-sc\t") != std::string::npos);
    std::remove(marks);
    std::remove(timing);
  }
  {  // Before the calibration (no B2TT, as in a run without the receiver): the SC-MRPC coincidences and the records.
    o.b2ttRecords = 1000;
    e88filter::ScFilterRun run;
    CHECK(run.Begin(o, 31, marks, error));
    const auto tf = Frame(600, {{0, 49995}, {1, 50005}, {20, 50000}, {21, 50010},  // SC-MRPC coincidence at 50000
                                {22, 50900}, {22, 51200}, {23, 195000}, {23, 201000}, {24, 100000}},
                          {{189000, 6000}});  // record at 195000, no prediction: window [184000, 195500]
    auto n = Bytes(tf);
    const auto* data = reinterpret_cast<const std::uint8_t*>(tf.data());
    CHECK(run.Process(data, n));
    int sizeErrors = 0;
    const auto kept = Edges(run.Output(data, n), n, sizeErrors);
    const std::set<std::tuple<int, bool, long>> want = {L(0, 49995), L(1, 50005), L(20, 50000), L(21, 50010), L(22, 50900),
                                                        L(23, 195000)};
    CHECK(kept == want);
    CHECK_EQ(sizeErrors, 0);
    CHECK_EQ(run.Counts().scMrpcPass, std::uint64_t{1});
    CHECK_EQ(run.Counts().windowed.windows, std::uint64_t{2});
    run.End();
    std::remove(marks);
    std::remove(timing);
  }
  {  // Prescaled frames are written whole; bad windows are refused.
    o.prescale = 1;
    o.b2ttRecords = 1000;
    e88filter::ScFilterRun run;
    CHECK(run.Begin(o, 32, marks, error));
    const auto tf = Frame(700, {{0, 49995}, {1, 50005}, {20, 50000}, {21, 50010}, {24, 100000}}, {});
    auto n = Bytes(tf);
    const auto* data = reinterpret_cast<const std::uint8_t*>(tf.data());
    CHECK(run.Process(data, n));
    CHECK(run.Output(data, n) == data && n == Bytes(tf));
    run.End();
    std::remove(marks);
    std::remove(timing);
    o.haveWinScMrpc = true;
    o.winScMrpcLoNs = 10;
    o.winScMrpcHiNs = -10;
    CHECK(!run.Begin(o, 33, marks, error));
    CHECK(error.find("low edge above") != std::string::npos);
    std::remove(marks);
    std::remove(timing);
  }
  for (const char* f : {"bw_det.txt", "bw_map.txt", "bw_set.txt"}) std::remove(f);
  std::cout << (gFailures ? "test_b2ttsc_window: FAIL\n" : "test_b2ttsc_window: PASS\n");
  return gFailures ? 1 : 0;
}
