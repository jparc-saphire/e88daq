// Unit test of the SC and MRPC coincidence filter and of the run with kind sc-mrpc, on time frames built in memory.
// Detector definition: SC module 0 and MRPC module 0, 4 segments x 2 sides each, and an AC plane, on one front-end module.
// SC segment s: up on ch 2s, down on ch 2s+1. MRPC segment s: up on ch 20+2s, down on ch 21+2s. AC on ch 40.
#include <cstdio>
#include <fstream>
#include <string>

#include "Builder.hh"
#include "RunSettings.hh"
#include "ScFilterRun.hh"
#include "ScMrpcFilter.hh"

using namespace ndatest;

namespace {

constexpr std::uint32_t kFem = 0xc0000210;  // 192.0.2.16
constexpr double kLsb = 1.0 / 1024;         // ns
constexpr std::uint32_t kTicksPerNs = 1024;

void WriteParams(nda::e88::DetectorDef& def, nda::e88::ChannelMap& map, bool withMrpc = true) {
  std::ofstream("sm_det.txt") << "#! format detector_def v1\nSC 0 0 4 2 LT\n" << (withMrpc ? "MRPC 0 0 4 2 LT\n" : "")
                              << "AC 0 0 1 1 LT\n";
  std::ofstream m("sm_map.txt");
  m << "#! format channel_map v1\n#! valid_runs 0 999999\n";
  for (int s = 0; s < 4; ++s)
    for (int side = 0; side < 2; ++side) {
      m << "192.0.2.16 " << 2 * s + side << " SC 0 0 " << s << " " << side << " SC-" << s << (side ? "D" : "U") << "\n";
      if (withMrpc) m << "192.0.2.16 " << 20 + 2 * s + side << " MRPC 0 0 " << s << " " << side << " RPC-" << s << (side ? "D" : "U") << "\n";
    }
  m << "192.0.2.16 40 AC 0 0 0 0 AC0\n";
  m.close();
  std::string error;
  CHECK(nda::e88::ReadDetectorDef("sm_det.txt", def, error));
  CHECK(nda::e88::ReadChannelMap("sm_map.txt", def, map, error));
}

struct Edge {
  std::uint32_t ch;
  double tNs;
};
std::vector<std::uint64_t> Frame(const std::vector<Edge>& edges, std::uint32_t frameId = 100,
                                 std::vector<std::uint64_t> extra = {}) {
  std::vector<std::uint64_t> a = extra;
  for (const auto& e : edges) a.push_back(Leading(e.ch, 100, static_cast<std::uint32_t>(e.tNs * kTicksPerNs)));
  a.push_back(Delimiter1(frameId));
  a.push_back(Delimiter2(0, 0));
  return BuildTimeFrame(frameId, {Stf{kFem, ::SubTimeFrame::TDC64H, 0, -1, {a}}});
}

e88filter::ScMrpcResult Judge(e88filter::ScMrpcFilter& f, const std::vector<std::uint64_t>& tf) {
  nda::format::TimeFrameView view;
  std::string error;
  CHECK(nda::format::ParseTimeFrame(reinterpret_cast<const std::uint8_t*>(tf.data()), Bytes(tf), view, error));
  return f.Judge(view);
}

// SC segment s pair around t (up t-5, down t+5: mean t), MRPC segment s pair around t.
std::vector<Edge> ScPair(int s, double t) { return {{std::uint32_t(2 * s), t - 5}, {std::uint32_t(2 * s + 1), t + 5}}; }
std::vector<Edge> MrpcPair(int s, double t) { return {{std::uint32_t(20 + 2 * s), t - 5}, {std::uint32_t(21 + 2 * s), t + 5}}; }
std::vector<Edge> Cat(std::vector<Edge> a, const std::vector<Edge>& b) {
  a.insert(a.end(), b.begin(), b.end());
  return a;
}

// Column `name` of a marks line, by the header line.
std::string Column(const std::string& header, const std::string& line, const std::string& name) {
  auto split = [](const std::string& s) {
    std::vector<std::string> out;
    std::string cur;
    for (char c : s) {
      if (c == '\t') { out.push_back(cur); cur.clear(); } else { cur += c; }
    }
    out.push_back(cur);
    return out;
  };
  auto h = split(header.substr(header.rfind('#') == 0 ? 2 : 0));
  auto v = split(line);
  for (std::size_t i = 0; i < h.size() && i < v.size(); ++i)
    if (h[i] == name) return v[i];
  return "?";
}

}  // namespace

int main() {
  nda::e88::DetectorDef def;
  nda::e88::ChannelMap map;
  WriteParams(def, map);
  std::string error;
  e88filter::ScMrpcConfig c;
  c.scPairNs = 50;
  c.mrpcPairNs = 50;
  c.coincidenceLoNs = -50;
  c.coincidenceHiNs = 50;
  c.tdcLsbNs = kLsb;
  c.b2ttDataType = 0x2b;
  e88filter::ScMrpcFilter f;
  CHECK(f.Configure(def, map, c, error));
  CHECK_EQ(f.ScCounters(), std::size_t{4});
  CHECK_EQ(f.MrpcCounters(), std::size_t{4});
  CHECK_EQ(f.ChannelsUsed(), std::size_t{16});

  // An SC pair of segment 1 and an MRPC pair of segment 2, 20 ns apart: different counters, the ORs coincide.
  auto r = Judge(f, Frame(Cat(ScPair(1, 1000), MrpcPair(2, 1020))));
  CHECK(r.pass && r.scPairs == 1 && r.mrpcPairs == 1 && r.coincidences == 1);
  CHECK_EQ(r.leading, std::uint64_t{4});
  CHECK(!Judge(f, Frame(Cat(ScPair(1, 1000), MrpcPair(2, 1100)))).pass);   // 100 ns apart
  CHECK(Judge(f, Frame(Cat(ScPair(1, 1000), MrpcPair(2, 1050)))).pass);    // exactly at the window
  CHECK(!Judge(f, Frame(Cat(ScPair(1, 1000), MrpcPair(2, 1051)))).pass);
  CHECK(Judge(f, Frame(Cat(ScPair(1, 1000), MrpcPair(0, 960)))).pass);     // MRPC 40 ns before the SC
  // Only one side: no pair, no pass.
  CHECK(!Judge(f, Frame(Cat(ScPair(1, 1000), {{20, 1000}}))).pass);
  CHECK(!Judge(f, Frame(Cat({{2, 1000}}, MrpcPair(0, 1000)))).pass);
  CHECK(!Judge(f, Frame(ScPair(1, 1000))).pass);                            // SC pair alone
  CHECK(!Judge(f, Frame(MrpcPair(1, 1000))).pass);                          // MRPC pair alone
  // Up of segment 0 and down of segment 1 are not a pair.
  CHECK(!Judge(f, Frame(Cat({{0, 1000}, {3, 1000}}, MrpcPair(0, 1000)))).pass);
  // An SC pair outside its own window (60 ns between up and down) is not a pair.
  CHECK(!Judge(f, Frame(Cat({{2, 970}, {3, 1030}}, MrpcPair(0, 1000)))).pass);
  // Several pairs: one MRPC pair far away, another one coincident.
  r = Judge(f, Frame(Cat(Cat(ScPair(1, 1000), MrpcPair(2, 3000)), MrpcPair(3, 1010))));
  CHECK(r.pass && r.scPairs == 1 && r.mrpcPairs == 2 && r.coincidences == 1);
  // Two SC pairs and two MRPC pairs with two coincidences.
  r = Judge(f, Frame(Cat(Cat(ScPair(0, 1000), ScPair(1, 2000)), Cat(MrpcPair(0, 1010), MrpcPair(1, 2010)))));
  CHECK(r.pass && r.scPairs == 2 && r.mrpcPairs == 2 && r.coincidences == 2);
  // AC alone, nothing, and the state of the previous time frame does not leak.
  CHECK(!Judge(f, Frame({{40, 1000}})).pass);
  CHECK(!Judge(f, Frame({})).pass);
  CHECK(!Judge(f, Frame({{2, 1000}})).pass);
  // A B2TT record (type 0x2b, 5 words) whose payload looks like the edges of an SC pair and an MRPC pair: not read as hits.
  {
    const std::uint64_t header = (std::uint64_t{0x2b} << 58) | (std::uint64_t{5} << 44);
    const auto tf = Frame({}, 100, {header, Leading(2, 100, 1000), Leading(3, 100, 1000), Leading(20, 100, 1000), Leading(21, 100, 1000)});
    CHECK(!Judge(f, tf).pass);
  }
  // An asymmetric window: t(MRPC) - t(SC) in [-10, 10], then [0, 50] (sign of the difference).
  {
    e88filter::ScMrpcFilter g;
    auto d = c;
    d.coincidenceLoNs = -10;
    d.coincidenceHiNs = 10;
    CHECK(g.Configure(def, map, d, error));
    CHECK(Judge(g, Frame(Cat(ScPair(1, 1000), MrpcPair(2, 1005)))).pass);
    CHECK(!Judge(g, Frame(Cat(ScPair(1, 1000), MrpcPair(2, 1020)))).pass);
    d.coincidenceLoNs = 0;
    d.coincidenceHiNs = 50;
    CHECK(g.Configure(def, map, d, error));
    CHECK(Judge(g, Frame(Cat(ScPair(1, 1000), MrpcPair(2, 1020)))).pass);   // MRPC later than the SC: inside
    CHECK(!Judge(g, Frame(Cat(ScPair(1, 1000), MrpcPair(2, 980)))).pass);   // MRPC earlier: outside
  }
  // Parameters that do not allow the filter.
  {
    e88filter::ScMrpcFilter g;
    auto bad = c;
    bad.scPairNs = 0;
    CHECK(!g.Configure(def, map, bad, error));
    bad = c;
    bad.mrpcPairNs = 0;
    CHECK(!g.Configure(def, map, bad, error));
    bad = c;
    bad.tdcLsbNs = 0;
    CHECK(!g.Configure(def, map, bad, error));
    bad = c;
    bad.coincidenceLoNs = 60;
    CHECK(!g.Configure(def, map, bad, error));
    CHECK(error.find("low edge") != std::string::npos);
    nda::e88::DetectorDef d2;
    nda::e88::ChannelMap m2;
    WriteParams(d2, m2, false);
    CHECK(!g.Configure(d2, m2, c, error));
    CHECK(error.find("no MRPC plane") != std::string::npos);
    WriteParams(d2, m2, true);
    std::ofstream("sm_map2.txt") << "#! format channel_map v1\n#! valid_runs 0 999999\n192.0.2.16 0 SC 0 0 0 0 SC-0U\n"
                                    "192.0.2.16 1 SC 0 0 0 1 SC-0D\n192.0.2.16 40 AC 0 0 0 0 AC0\n";
    nda::e88::ChannelMap m3;
    CHECK(nda::e88::ReadChannelMap("sm_map2.txt", d2, m3, error));
    CHECK(!g.Configure(d2, m3, c, error));
    CHECK(error.find("no channel of the MRPC") != std::string::npos);
  }

  // A run with kind sc-mrpc: the coincident time frames and the prescaled ones are kept, with the reasons in the marks.
  {
    std::ofstream("sm_set.txt") << "#! format settings v1\ntdc_lsb_ns 0.0009765625\nb2tt_data_type 0x2b\nsc_pair_window 50\n"
                                   "mrpc_pair_window 50\ne88sw_mrpc -50 50\n";
    e88filter::ScFilterOptions o;
    o.kind = e88filter::FilterKind::kScMrpc;
    o.prescale = 10;
    o.prescaleOffset = 3;
    o.param.detectorDef = "sm_det.txt";
    o.param.channelMap = "sm_map.txt";
    o.param.settings = "sm_set.txt";
    e88filter::ScFilterRun run;
    std::remove("sm.marks.tsv");
    CHECK(run.Begin(o, 20, "sm.marks.tsv", error));
    const auto coincident = Frame(Cat(ScPair(1, 1000), MrpcPair(2, 1020)));
    const auto scOnly = Frame(ScPair(1, 1000));
    const auto far = Frame(Cat(ScPair(1, 1000), MrpcPair(2, 1500)));
    const std::vector<std::uint64_t> garbage(4, 0x1234);
    for (int i = 0; i < 40; ++i) {
      const bool isCoincident = i % 4 == 0 && i != 8;
      const auto& tf = i == 8 ? garbage : isCoincident ? coincident : i % 4 == 1 ? scOnly : far;
      const bool k = run.Process(reinterpret_cast<const std::uint8_t*>(tf.data()), i == 8 ? 32 : Bytes(tf));
      const bool expected = isCoincident || i % 10 == 3 || i == 8;  // garbage is kept: it cannot be judged
      CHECK_EQ(k, expected);
    }
    CHECK_EQ(run.Counts().scMrpcPass, std::uint64_t{9});
    CHECK_EQ(run.Counts().malformed, std::uint64_t{1});
    CHECK_EQ(run.Counts().prescaled, std::uint64_t{4});
    CHECK_EQ(run.Counts().scPass, std::uint64_t{0});
    const std::string summary = run.End();
    CHECK(summary.find("\"filter\": \"sc_mrpc\"") != std::string::npos);
    CHECK(summary.find("\"sc_mrpc_pass\": 9") != std::string::npos);
    CHECK(summary.find("\"sc_mrpc_window_ns\": [-50, 50]") != std::string::npos);
    CHECK(summary.find("\"mrpc_counters\": 4") != std::string::npos);
    std::ifstream marks("sm.marks.tsv");
    std::string line;
    std::getline(marks, line);
    CHECK(line.find("sc_mrpc_coincidences") != std::string::npos);
    const std::string header = line;
    int scmLines = 0, psLines = 0;
    while (std::getline(marks, line)) {
      if (line.find("\tsc-mrpc") != std::string::npos) {
        ++scmLines;
        CHECK(Column(header, line, "mrpc_pairs") == "1" && Column(header, line, "sc_mrpc_coincidences") == "1");
      }
      if (line.find("prescale") != std::string::npos) ++psLines;
    }
    CHECK_EQ(scmLines, 9);
    CHECK_EQ(psLines, 4);
    e88filter::ScFilterRun again;
    CHECK(!again.Begin(o, 20, "sm.marks.tsv", error));  // outputs are never overwritten
    std::remove("sm.marks.tsv");
    // Without e88sw_mrpc in the settings and without the option, the run does not begin; the option replaces it.
    std::ofstream("sm_set2.txt") << "#! format settings v1\ntdc_lsb_ns 0.0009765625\nsc_pair_window 50\nmrpc_pair_window 50\n";
    o.param.settings = "sm_set2.txt";
    std::remove("sm2.marks.tsv");
    CHECK(!again.Begin(o, 20, "sm2.marks.tsv", error));
    CHECK(error.find("no SC-MRPC coincidence window") != std::string::npos);
    std::remove("sm2.marks.tsv");
    o.haveScMrpcWindow = true;
    o.scMrpcLoNs = -10;
    o.scMrpcHiNs = 10;
    CHECK(again.Begin(o, 20, "sm2.marks.tsv", error));
    CHECK(again.Process(reinterpret_cast<const std::uint8_t*>(Frame(Cat(ScPair(1, 1000), MrpcPair(2, 1005))).data()),
                        Bytes(Frame(Cat(ScPair(1, 1000), MrpcPair(2, 1005))))));
    again.End();
    std::remove("sm2.marks.tsv");
  }
  {  // run settings accept the kind
    e88filter::RunSettings s{"sc", 100};
    std::ofstream("sm_rs.txt") << "kind sc-mrpc\nprescale 50\n";
    CHECK(e88filter::ReadRunSettings("sm_rs.txt", s, error));
    CHECK(s.kind == "sc-mrpc" && s.prescale == 50);
    std::ofstream("sm_rs.txt") << "kind scmrpcslim\nprescale 7\n";  // the first name of the kind
    CHECK(e88filter::ReadRunSettings("sm_rs.txt", s, error));
    CHECK(s.kind == "sc-mrpc-pairs" && s.prescale == 7);
    e88filter::FilterKind fk;
    CHECK(e88filter::ParseKind("scmrpc", fk) && fk == e88filter::FilterKind::kScMrpc);
    std::remove("sm_rs.txt");
  }
  for (const char* f : {"sm_det.txt", "sm_map.txt", "sm_map2.txt", "sm_set.txt", "sm_set2.txt"}) std::remove(f);
  std::cout << (gFailures ? "test_scmrpc_filter: FAIL\n" : "test_scmrpc_filter: PASS\n");
  return gFailures ? 1 : 0;
}
