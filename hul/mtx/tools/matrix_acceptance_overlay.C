// Build an acceptance mask from a reference TH2, without modifying its bins.
// Writes the masks sc_mrpc_acceptance_<narrow|1bin>[_alltracks].csv and a figure to the output directory.
//   ROOT_INCLUDE_PATH=<custom-plot>/root root -l -b -q 'hul/mtx/tools/matrix_acceptance_overlay.C("<in.root>", "<key>", "<out dir>")'
#include "PlotStyle.h"   // from custom-plot (root/), e.g. ROOT_INCLUDE_PATH=<custom-plot>/root
#include <TCanvas.h>
#include <TFile.h>
#include <TH2.h>
#include <TLegend.h>
#include <TLine.h>
#include <TLatex.h>
#include <TROOT.h>
#include <TSystem.h>
#include <algorithm>
#include <cmath>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

void matrix_acceptance_overlay(
    const char* input,
    const char* key,
    const char* output,
    const char* display_key = "",
    int margin_bins = 1,
    const char* field_label = "") {
  if (margin_bins != 0 && margin_bins != 1)
    throw std::runtime_error("margin_bins must be 0 (narrow) or 1 (one-bin margin)");
  gROOT->SetBatch(kTRUE);
  TFile file(input, "READ");
  if (file.IsZombie()) throw std::runtime_error("Cannot open input ROOT file");
  auto* reference = dynamic_cast<TH2*>(file.Get(key));
  if (!reference) throw std::runtime_error("Requested reference TH2 does not exist");
  const bool separate_display = display_key && display_key[0];
  const bool label_field = field_label && field_label[0];
  auto* h = separate_display ? dynamic_cast<TH2*>(file.Get(display_key)) : reference;
  if (!h) throw std::runtime_error("Requested display TH2 does not exist");
  const int nx = reference->GetNbinsX(), ny = reference->GetNbinsY();
  if (h->GetNbinsX()!=nx || h->GetNbinsY()!=ny)
    throw std::runtime_error("Reference and display bin counts differ");
  for (int i=1; i<=nx+1; ++i)
    if (h->GetXaxis()->GetBinLowEdge(i)!=reference->GetXaxis()->GetBinLowEdge(i))
      throw std::runtime_error("Reference and display X bin edges differ");
  for (int j=1; j<=ny+1; ++j)
    if (h->GetYaxis()->GetBinLowEdge(j)!=reference->GetYaxis()->GetBinLowEdge(j))
      throw std::runtime_error("Reference and display Y bin edges differ");
  std::vector<std::vector<bool>> seed(nx, std::vector<bool>(ny, false));
  std::vector<std::vector<bool>> accept = seed;
  int nseed = 0, naccept = 0;
  for (int x = 0; x < nx; ++x) for (int y = 0; y < ny; ++y) {
    const double value = reference->GetBinContent(x+1, y+1);
    if (!std::isfinite(value) || value < 0) throw std::runtime_error("Invalid reference counts");
    seed[x][y] = value > 0;
    nseed += seed[x][y];
  }
  // A zero margin retains only seed bins; margin one adds all eight neighbors.
  for (int x = 0; x < nx; ++x) for (int y = 0; y < ny; ++y) if (seed[x][y]) {
    for (int dx = -margin_bins; dx <= margin_bins; ++dx) for (int dy = -margin_bins; dy <= margin_bins; ++dy) {
      const int a = x+dx, b = y+dy;
      if (a >= 0 && a < nx && b >= 0 && b < ny) accept[a][b] = true;
    }
  }
  // Independent inverse-neighborhood check catches propagation and wraparound.
  for (int x = 0; x < nx; ++x) for (int y = 0; y < ny; ++y) {
    bool expected = false;
    for (int a = std::max(0,x-margin_bins); a <= std::min(nx-1,x+margin_bins); ++a)
      for (int b = std::max(0,y-margin_bins); b <= std::min(ny-1,y+margin_bins); ++b)
        expected = expected || seed[a][b];
    if (expected != accept[x][y]) throw std::runtime_error("Dilation validation failed");
    naccept += accept[x][y];
  }
  gSystem->mkdir(output, kTRUE);
  const std::string mode = margin_bins == 0 ? "narrow" : "1bin";
  const std::string rule = margin_bins == 0 ? "regular bins with content > 0 only; no expansion" : "one 3x3 dilation of regular bins with content > 0; no wrapping";
  const std::string base = std::string(output) + "/sc_mrpc_acceptance_" + mode + (separate_display ? "_alltracks" : "");
  std::ofstream csv(base + ".csv");
  csv << "sc_cluster,mrpc_cluster,root_bin_x,root_bin_y,sc_low,sc_high,mrpc_low,mrpc_high,reference_count,occupied,accept\n";
  for (int x = 0; x < nx; ++x) for (int y = 0; y < ny; ++y) {
    csv << h->GetXaxis()->GetBinCenter(x+1) << ',' << h->GetYaxis()->GetBinCenter(y+1)
        << ',' << x+1 << ',' << y+1 << ',' << h->GetXaxis()->GetBinLowEdge(x+1)
        << ',' << h->GetXaxis()->GetBinUpEdge(x+1) << ',' << h->GetYaxis()->GetBinLowEdge(y+1)
        << ',' << h->GetYaxis()->GetBinUpEdge(y+1) << ',' << reference->GetBinContent(x+1,y+1)
        << ',' << seed[x][y] << ',' << accept[x][y] << '\n';
  }
  double flow = 0;
  for (int x=0; x<=nx+1; ++x) for (int y=0; y<=ny+1; ++y)
    if (x==0 || x==nx+1 || y==0 || y==ny+1) flow += h->GetBinContent(x,y);
  std::ofstream meta(base + "_summary.json");
  meta << "{\n  \"histogram\": \"" << h->GetName() << "\",\n  \"reference_histogram\": \"" << key << "\",\n  \"nx\": " << nx << ", \"ny\": " << ny
       << ",\n  \"occupied_bins\": " << nseed << ", \"accepted_bins\": " << naccept
       << ",\n  \"regular_bin_sum\": " << h->Integral() << ", \"excluded_flow_bin_sum\": " << flow
       << ",\n  \"margin_bins\": " << margin_bins << ",\n  \"rule\": \"" << rule << "\",\n"
       << "  \"validation\": \"PASS: independent inverse-neighborhood check for every bin\",\n"
       << "  \"rate_or_efficiency_claim\": false\n}\n";

  // Python plotting packages are unavailable; use the pinned ROOT style.
  style(true, false);
  gStyle->SetPalette(kViridis);
  gStyle->SetNumberContours(255);
  auto* canvas = new TCanvas("matrix_acceptance", "SC-MRPC matrix acceptance", 1250, 950);
  canvas->SetLeftMargin(.11); canvas->SetRightMargin(label_field ? .18 : .14);
  canvas->SetBottomMargin((separate_display || label_field) ? .18 : .14); canvas->SetTopMargin(.13);
  h->GetXaxis()->SetTitle("SC slat cluster (2 slats / bin)");
  h->GetYaxis()->SetTitle("MRPC strip cluster (2 strips / bin)");
  h->GetZaxis()->SetTitle("Counts / bin");
  for (auto* axis : {h->GetXaxis(), h->GetYaxis(), h->GetZaxis()}) {
    axis->SetTitleSize(26); axis->SetLabelSize(23);
    axis->SetLabelFont(43); axis->SetTitleFont(43);
  }
  h->GetXaxis()->SetTitleOffset(1.5); h->GetYaxis()->SetTitleOffset(1.5);
  h->GetZaxis()->SetTitleOffset(label_field ? 1.2 : (separate_display ? 1.65 : 1.2));
  h->GetXaxis()->SetNdivisions(511); h->GetYaxis()->SetNdivisions(506);
  h->SetMinimum(0); h->SetMaximum(h->GetMaximum()*1.02);
  h->Draw("COLZ");
  canvas->Update();
  // Faint exact bin boundaries make the one-bin margin directly readable.
  for (int x=0; x<=nx; ++x) {
    double xx = x==nx ? h->GetXaxis()->GetXmax() : h->GetXaxis()->GetBinLowEdge(x+1);
    auto* l = new TLine(xx,h->GetYaxis()->GetXmin(),xx,h->GetYaxis()->GetXmax());
    l->SetLineColor(kGray); l->SetLineStyle(3); l->Draw();
  }
  for (int y=0; y<=ny; ++y) {
    double yy = y==ny ? h->GetYaxis()->GetXmax() : h->GetYaxis()->GetBinLowEdge(y+1);
    auto* l = new TLine(h->GetXaxis()->GetXmin(),yy,h->GetXaxis()->GetXmax(),yy);
    l->SetLineColor(kGray); l->SetLineStyle(3); l->Draw();
  }
  std::vector<std::vector<double>> edges;
  auto inside = [&](int x,int y){return x>=0 && x<nx && y>=0 && y<ny && accept[x][y];};
  for (int x=0; x<nx; ++x) for (int y=0; y<ny; ++y) if (accept[x][y]) {
    const double xl=h->GetXaxis()->GetBinLowEdge(x+1), xr=h->GetXaxis()->GetBinUpEdge(x+1);
    const double yl=h->GetYaxis()->GetBinLowEdge(y+1), yr=h->GetYaxis()->GetBinUpEdge(y+1);
    if (!inside(x-1,y)) edges.push_back({xl,yl,xl,yr});
    if (!inside(x+1,y)) edges.push_back({xr,yl,xr,yr});
    if (!inside(x,y-1)) edges.push_back({xl,yl,xr,yl});
    if (!inside(x,y+1)) edges.push_back({xl,yr,xr,yr});
  }
  const int borderColor=TColor::GetColor("#D55E00");
  for (int pass=0; pass<2; ++pass) for (const auto& e:edges) {
    auto* l = new TLine(e[0],e[1],e[2],e[3]);
    l->SetLineColor(pass ? borderColor : kWhite);
    l->SetLineWidth(pass ? 3 : 7); l->Draw();
  }
  auto* sample = new TLine(); sample->SetLineColor(borderColor); sample->SetLineWidth(3);
  auto* legend = new TLegend(.13,.76,.34,.86);
  legend->SetBorderSize(0); legend->SetFillStyle(0);
  legend->SetTextFont(43); legend->SetTextSize(18);
  legend->AddEntry(sample,"Acceptance boundary","l");
  legend->AddEntry((TObject*)nullptr,margin_bins == 0 ? "Occupied reference bins only" : "Hit bin + 8 neighbors","");
  legend->AddEntry((TObject*)nullptr,Form("%d / %d bins accepted",naccept,nx*ny),"");
  if (!separate_display && !label_field) legend->Draw();
  TLatex label; label.SetNDC(); label.SetTextFont(43); label.SetTextSize(30);
  std::string heading = separate_display
      ? (margin_bins == 0 ? "SC-MRPC narrow: no tracking requirement" : "SC-MRPC: no tracking requirement")
      : (margin_bins == 0 ? "SC-MRPC narrow acceptance: occupied bins only" : "SC-MRPC acceptance: one-bin margin");
  if (label_field) heading = std::string(field_label) + " | " +
      (margin_bins == 0 ? "narrow" : "one-bin margin") +
      (separate_display ? " | no tracking requirement" : " | same-module STS/GTR");
  label.DrawLatex(.11,.945,heading.c_str());
  label.SetTextSize(22);
  label.DrawLatex(.11,.905,separate_display ? Form("Display: %s | Mask: %s",h->GetName(),key) : key);
  label.SetTextSize(21);
  if (separate_display || label_field) {
    label.DrawLatex(.11,.045,Form("Orange outline: %d-bin %s acceptance from the tracking-selected sample",naccept,mode.c_str()));
    label.DrawLatex(.11,.015,margin_bins == 0 ? "Accept: reference bin content > 0 | No margin | Underflow / overflow excluded" : "Seed: reference bin content > 0 | One 3-by-3 expansion | Underflow / overflow excluded");
  } else {
    label.DrawLatex(.11,.04,margin_bins == 0 ? "Accept: reference bin content > 0 | No margin | Underflow / overflow excluded" : "Seed: bin content > 0 | One 3-by-3 expansion | Underflow / overflow excluded");
  }
  canvas->RedrawAxis(); canvas->SaveAs((base+".png").c_str());
  std::cout << "VALIDATED margin=" << margin_bins << " seed=" << nseed << " accept=" << naccept << "/" << nx*ny
            << " regular_sum=" << h->Integral() << " flow_sum=" << flow << std::endl;
}
