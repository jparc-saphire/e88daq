// Unit test of the E16 trigger and SC coincidence filter and of the run with kind e16-sc, on time frames built in memory.
// Detector definition: SC module 0, 4 segments x 2 sides, TRIG module 0 layer 0 (the E88 trigger) and layer 3 (the E16
// trigger accept), on one front-end module. SC segment s: up on ch 2s, down on ch 2s+1. E88 trigger on ch 30, accept on ch 31.
#include <cstdio>
#include <fstream>
#include <string>

#include "Builder.hh"
#include "E16ScFilter.hh"
#include "RunSettings.hh"
#include "ScFilterRun.hh"

using namespace ndatest;

namespace {

constexpr std::uint32_t kFem = 0xc0000210;  // 192.0.2.16
constexpr double kLsb = 1.0 / 1024;         // ns
constexpr std::uint32_t kTicksPerNs = 1024;
constexpr std::uint32_t kAccept = 31;

void WriteParams(nda::e88::DetectorDef& def, nda::e88::ChannelMap& map, bool withAccept = true) {
  std::ofstream("es_det.txt") << "#! format detector_def v1\nSC 0 0 4 2 LT\nTRIG 0 0 1 1 LT\n"
                              << (withAccept ? "TRIG 0 3 1 1 LT\n" : "");
  std::ofstream m("es_map.txt");
  m << "#! format channel_map v1\n#! valid_runs 0 999999\n";
  for (int s = 0; s < 4; ++s)
    for (int side = 0; side < 2; ++side)
      m << "192.0.2.16 " << 2 * s + side << " SC 0 0 " << s << " " << side << " SC-" << s << (side ? "D" : "U") << "\n";
  m << "192.0.2.16 30 TRIG 0 0 0 0 T1\n";
  if (withAccept) m << "192.0.2.16 31 TRIG 0 3 0 0 E16-ACC\n";
  m.close();
  std::string error;
  CHECK(nda::e88::ReadDetectorDef("es_det.txt", def, error));
  CHECK(nda::e88::ReadChannelMap("es_map.txt", def, map, error));
}

struct Edge {
  std::uint32_t ch;
  double tNs;
};
// Edges in one heartbeat frame; edges at or after 524288 ns go to the next heartbeat frame of the same time frame.
std::vector<std::uint64_t> Frame(const std::vector<Edge>& edges, std::uint32_t frameId = 100) {
  std::vector<std::uint64_t> a, b;
  for (const auto& e : edges) {
    if (e.tNs < 524288) a.push_back(Leading(e.ch, 100, static_cast<std::uint32_t>(e.tNs * kTicksPerNs)));
    else b.push_back(Leading(e.ch, 100, static_cast<std::uint32_t>((e.tNs - 524288) * kTicksPerNs)));
  }
  a.push_back(Delimiter1(frameId));
  a.push_back(Delimiter2(0, 0));
  std::vector<std::vector<std::uint64_t>> hbfs{a};
  if (!b.empty()) {
    b.push_back(Delimiter1(frameId + 1));
    b.push_back(Delimiter2(0, 0));
    hbfs.push_back(b);
  }
  return BuildTimeFrame(frameId, {Stf{kFem, ::SubTimeFrame::TDC64H, 0, -1, hbfs}});
}

e88filter::E16ScResult Judge(e88filter::E16ScFilter& f, const std::vector<std::uint64_t>& tf) {
  nda::format::TimeFrameView view;
  std::string error;
  CHECK(nda::format::ParseTimeFrame(reinterpret_cast<const std::uint8_t*>(tf.data()), Bytes(tf), view, error));
  return f.Judge(view);
}

std::vector<Edge> ScPair(int s, double t) { return {{std::uint32_t(2 * s), t - 5}, {std::uint32_t(2 * s + 1), t + 5}}; }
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
  e88filter::E16ScConfig c;
  c.scPairNs = 50;
  c.coincidenceLoNs = -2000;  // the SC comes about 1.9 us before the accept
  c.coincidenceHiNs = -1800;
  c.tdcLsbNs = kLsb;
  c.b2ttDataType = 0x2b;
  e88filter::E16ScFilter f;
  CHECK(f.Configure(def, map, c, error));
  CHECK_EQ(f.ScCounters(), std::size_t{4});
  CHECK_EQ(f.ScChannels(), std::size_t{8});
  CHECK_EQ(f.AcceptChannels(), std::size_t{1});

  // SC pair of segment 1 at 1000 ns, accept at 2900 ns: t(SC) - t(accept) = -1900.
  auto r = Judge(f, Frame(Cat(ScPair(1, 1000), {{kAccept, 2900}})));
  CHECK(r.pass && r.accepts == 1 && r.scPairs == 1 && r.coincidences == 1);
  CHECK_EQ(r.leading, std::uint64_t{2});
  CHECK(Judge(f, Frame(Cat(ScPair(1, 1000), {{kAccept, 3000}}))).pass);    // -2000: low edge
  CHECK(!Judge(f, Frame(Cat(ScPair(1, 1000), {{kAccept, 3001}}))).pass);   // -2001
  CHECK(Judge(f, Frame(Cat(ScPair(1, 1000), {{kAccept, 2800}}))).pass);    // -1800: high edge
  CHECK(!Judge(f, Frame(Cat(ScPair(1, 1000), {{kAccept, 2799}}))).pass);
  CHECK(!Judge(f, Frame(Cat(ScPair(1, 3000), {{kAccept, 1100}}))).pass);   // SC after the accept: sign matters
  // No accept, no SC pair, only one side, the E88 trigger in place of the accept.
  CHECK(!Judge(f, Frame(ScPair(1, 1000))).pass);
  CHECK(!Judge(f, Frame({{kAccept, 2900}})).pass);
  CHECK(!Judge(f, Frame({{2, 1000}, {kAccept, 2900}})).pass);
  CHECK(!Judge(f, Frame(Cat(ScPair(1, 1000), {{30, 2900}}))).pass);
  // Up of segment 0 and down of segment 1 are not a pair.
  CHECK(!Judge(f, Frame({{0, 1000}, {3, 1000}, {kAccept, 2900}})).pass);
  // Two accepts, one coincident; two SC pairs of different counters (SC-OR).
  r = Judge(f, Frame(Cat(Cat(ScPair(0, 1000), ScPair(3, 50000)), {{kAccept, 2900}, {kAccept, 20000}})));
  CHECK(r.pass && r.accepts == 2 && r.scPairs == 2 && r.coincidences == 1);
  // The SC pair at the end of one heartbeat frame and the accept in the next one of the same time frame.
  r = Judge(f, Frame(Cat(ScPair(2, 524000), {{kAccept, 524288 + 1612}})));  // -1900
  CHECK(r.pass && r.coincidences == 1);
  // State of the previous time frame does not leak.
  CHECK(!Judge(f, Frame({})).pass);
  CHECK(!Judge(f, Frame({{kAccept, 2900}})).pass);
  // A B2TT record (type 0x2b, 5 words) whose payload looks like an SC pair and an accept: not read as hits.
  {
    const std::uint64_t header = (std::uint64_t{0x2b} << 58) | (std::uint64_t{5} << 44);
    std::vector<std::uint64_t> a{header, Leading(2, 100, 1000 * kTicksPerNs), Leading(3, 100, 1000 * kTicksPerNs),
                                 Leading(kAccept, 100, 2900 * kTicksPerNs), 0};
    a.push_back(Delimiter1(100));
    a.push_back(Delimiter2(0, 0));
    const auto tf = BuildTimeFrame(100, {Stf{kFem, ::SubTimeFrame::TDC64H, 0, -1, {a}}});
    CHECK(!Judge(f, tf).pass);
  }
  // Configurations that do not allow the filter.
  {
    e88filter::E16ScFilter g;
    auto bad = c;
    bad.scPairNs = 0;
    CHECK(!g.Configure(def, map, bad, error));
    bad = c;
    bad.tdcLsbNs = 0;
    CHECK(!g.Configure(def, map, bad, error));
    bad = c;
    bad.coincidenceLoNs = 0;
    CHECK(!g.Configure(def, map, bad, error));
    CHECK(error.find("low edge") != std::string::npos);
    bad = c;
    bad.acceptLayer = 2;
    CHECK(!g.Configure(def, map, bad, error));
    CHECK(error.find("no plane TRIG module 0, layer 2") != std::string::npos);
    nda::e88::DetectorDef d2;
    nda::e88::ChannelMap m2;
    WriteParams(d2, m2, false);
    CHECK(!g.Configure(d2, m2, c, error));
    CHECK(error.find("E16 trigger accept") != std::string::npos);
    WriteParams(d2, m2, true);  // the files of the run below
    std::ofstream("es_map2.txt") << "#! format channel_map v1\n#! valid_runs 0 999999\n192.0.2.16 0 SC 0 0 0 0 SC-0U\n"
                                    "192.0.2.16 1 SC 0 0 0 1 SC-0D\n";
    nda::e88::DetectorDef d3;
    nda::e88::ChannelMap m3;
    std::ofstream("es_det2.txt") << "#! format detector_def v1\nSC 0 0 4 2 LT\nTRIG 0 3 1 1 LT\n";
    CHECK(nda::e88::ReadDetectorDef("es_det2.txt", d3, error));
    CHECK(nda::e88::ReadChannelMap("es_map2.txt", d3, m3, error));
    CHECK(!g.Configure(d3, m3, c, error));
    CHECK(error.find("no channel of the E16 trigger accept") != std::string::npos);
  }

  // A run with kind e16-sc: the coincident time frames and the prescaled ones are kept, with the reasons in the marks.
  {
    std::ofstream("es_set.txt") << "#! format settings v1\ntdc_lsb_ns 0.0009765625\nb2tt_data_type 0x2b\nsc_pair_window 50\n";
    e88filter::ScFilterOptions o;
    o.kind = e88filter::FilterKind::kE16Sc;
    o.prescale = 10;
    o.prescaleOffset = 3;
    o.param.detectorDef = "es_det.txt";
    o.param.channelMap = "es_map.txt";
    o.param.settings = "es_set.txt";
    e88filter::ScFilterRun run;
    std::remove("es.marks.tsv");
    // Without e16_sc in the settings and without the option, the run does not begin.
    CHECK(!run.Begin(o, 20, "es.marks.tsv", error));
    CHECK(error.find("no E16-SC coincidence window") != std::string::npos);
    std::remove("es.marks.tsv");
    o.haveE16ScWindow = true;
    o.e16ScLoNs = -2000;
    o.e16ScHiNs = -1800;
    CHECK(run.Begin(o, 20, "es.marks.tsv", error));
    const auto coincident = Frame(Cat(ScPair(1, 1000), {{kAccept, 2900}}));
    const auto scOnly = Frame(ScPair(1, 1000));
    const auto far = Frame(Cat(ScPair(1, 1000), {{kAccept, 9000}}));
    const std::vector<std::uint64_t> garbage(4, 0x1234);
    for (int i = 0; i < 40; ++i) {
      const bool isCoincident = i % 4 == 0 && i != 8;
      const auto& tf = i == 8 ? garbage : isCoincident ? coincident : i % 4 == 1 ? scOnly : far;
      const bool k = run.Process(reinterpret_cast<const std::uint8_t*>(tf.data()), i == 8 ? 32 : Bytes(tf));
      CHECK_EQ(k, isCoincident || i % 10 == 3 || i == 8);
    }
    CHECK_EQ(run.Counts().e16ScPass, std::uint64_t{9});
    CHECK_EQ(run.Counts().e16ScCoincidences, std::uint64_t{9});
    CHECK_EQ(run.Counts().e16Accepts, std::uint64_t{9 + 20});  // one in each coincident frame and each far frame (i % 4 == 2, 3)
    CHECK_EQ(run.Counts().malformed, std::uint64_t{1});
    CHECK_EQ(run.Counts().prescaled, std::uint64_t{4});
    const std::string summary = run.End();
    CHECK(summary.find("\"filter\": \"e16_sc\"") != std::string::npos);
    CHECK(summary.find("\"e16_sc_pass\": 9") != std::string::npos);
    CHECK(summary.find("\"e16_sc_window_ns\": [-2000, -1800]") != std::string::npos);
    CHECK(summary.find("\"accept_plane\": \"TRIG 0 3\"") != std::string::npos);
    std::ifstream marks("es.marks.tsv");
    std::string line;
    std::getline(marks, line);
    CHECK(line.find("e16_sc_coincidences") != std::string::npos);
    const std::string header = line;
    int esLines = 0;
    while (std::getline(marks, line))
      if (line.find("\te16-sc") != std::string::npos) {
        ++esLines;
        CHECK(Column(header, line, "e16_accepts") == "1" && Column(header, line, "e16_sc_coincidences") == "1");
      }
    CHECK_EQ(esLines, 9);
    std::remove("es.marks.tsv");
    // The window from the settings.
    std::ofstream("es_set2.txt") << "#! format settings v1\ntdc_lsb_ns 0.0009765625\nsc_pair_window 50\ne16_sc -1950 -1850\n";
    o.haveE16ScWindow = false;
    o.param.settings = "es_set2.txt";
    e88filter::ScFilterRun again;
    CHECK(again.Begin(o, 20, "es2.marks.tsv", error));
    CHECK(again.Process(reinterpret_cast<const std::uint8_t*>(coincident.data()), Bytes(coincident)));
    CHECK(again.End().find("\"e16_sc_window_ns\": [-1950, -1850]") != std::string::npos);
    std::remove("es2.marks.tsv");
  }
  {  // names of the kind
    e88filter::RunSettings s{"sc", 100};
    std::ofstream("es_rs.txt") << "kind e16-sc\nprescale 50\n";
    CHECK(e88filter::ReadRunSettings("es_rs.txt", s, error));
    CHECK(s.kind == "e16-sc" && s.prescale == 50);
    e88filter::FilterKind fk;
    CHECK(e88filter::ParseKind("e16-sc", fk) && fk == e88filter::FilterKind::kE16Sc);
    CHECK(std::string(e88filter::KindSuffix(fk)) == "e16-sc");
    std::remove("es_rs.txt");
  }
  for (const char* f : {"es_det.txt", "es_det2.txt", "es_map.txt", "es_map2.txt", "es_set.txt", "es_set2.txt"}) std::remove(f);
  std::cout << (gFailures ? "test_e16sc_filter: FAIL\n" : "test_e16sc_filter: PASS\n");
  return gFailures ? 1 : 0;
}
