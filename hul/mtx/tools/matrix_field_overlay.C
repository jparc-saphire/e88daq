// Compare the normal- and reverse-field masks (matrix-trigger-bindings.csv of each) in detector-cluster coordinates.
//   ROOT_INCLUDE_PATH=<custom-plot>/root root -l -b -q 'hul/mtx/tools/matrix_field_overlay.C("<normal.csv>", "<reverse.csv>", "<out dir>")'
#include "PlotStyle.h"   // from custom-plot (root/), e.g. ROOT_INCLUDE_PATH=<custom-plot>/root
#include <TBox.h>
#include <TCanvas.h>
#include <TH2D.h>
#include <TLegend.h>
#include <TLine.h>
#include <TLatex.h>
#include <TROOT.h>
#include <TSystem.h>
#include <array>
#include <fstream>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace field_overlay {
using Grid = std::array<std::array<bool,12>,22>;
struct Masks { Grid narrow{}, wide{}; };
std::vector<std::string> split(const std::string& line) {
  std::stringstream stream(line); std::vector<std::string> values; std::string value;
  while (std::getline(stream,value,',')) values.push_back(value);
  return values;
}
Masks read(const char* name) {
  std::ifstream stream(name); if (!stream) throw std::runtime_error("Cannot read mask CSV");
  std::string line; std::getline(stream,line); auto header=split(line);
  auto column=[&](const char* key) {
    for (size_t i=0;i<header.size();++i) if (header[i]==key) return i;
    throw std::runtime_error(std::string("Missing CSV column: ")+key);
  };
  const auto cx=column("sc_cluster"), cy=column("mrpc_cluster");
  const auto cn=column("accept_narrow"), cw=column("accept_1bin");
  Masks result; Grid seen{}; int count=0;
  while (std::getline(stream,line)) {
    if (!line.empty() && line.back()=='\r') line.pop_back();
    auto row=split(line);
    if (row.size()<=std::max(std::max(cx,cy),std::max(cn,cw))) throw std::runtime_error("Incomplete CSV row");
    const int x=std::stoi(row[cx]), y=std::stoi(row[cy]);
    if (x<0 || x>=22 || y<0 || y>=12 || seen[x][y]) throw std::runtime_error("Invalid/duplicate cluster");
    if ((row[cn]!="0" && row[cn]!="1") || (row[cw]!="0" && row[cw]!="1")) throw std::runtime_error("Invalid flag");
    result.narrow[x][y]=row[cn]=="1"; result.wide[x][y]=row[cw]=="1";
    if (result.narrow[x][y] && !result.wide[x][y]) throw std::runtime_error("Narrow is not a subset");
    seen[x][y]=true; ++count;
  }
  if (count!=264) throw std::runtime_error("Incomplete 22x12 grid");
  return result;
}
void boundary(const Grid& mask, int color, int width, int line_style) {
  auto inside=[&](int x,int y){return x>=0 && x<22 && y>=0 && y<12 && mask[x][y];};
  auto edge=[&](double x1,double y1,double x2,double y2) {
    auto* line=new TLine(x1,y1,x2,y2); line->SetLineColor(color);
    line->SetLineWidth(width); line->SetLineStyle(line_style); line->Draw();
  };
  for(int x=0;x<22;++x) for(int y=0;y<12;++y) if(mask[x][y]) {
    if(!inside(x-1,y))edge(x-.5,y-.5,x-.5,y+.5);
    if(!inside(x+1,y))edge(x+.5,y-.5,x+.5,y+.5);
    if(!inside(x,y-1))edge(x-.5,y-.5,x+.5,y-.5);
    if(!inside(x,y+1))edge(x-.5,y+.5,x+.5,y+.5);
  }
}
void plot(const Grid& normal, const Grid& reverse, const char* output, const char* mode) {
  int na=0,nb=0,common=0;
  for(int x=0;x<22;++x)for(int y=0;y<12;++y){na+=normal[x][y];nb+=reverse[x][y];common+=normal[x][y]&&reverse[x][y];}
  const std::string base=std::string(output)+"/sc_mrpc_field_overlay_"+mode;
  std::ofstream csv(base+".csv"); csv<<"sc_cluster,mrpc_cluster,normal_accept,reverse_accept,region\n";
  std::ofstream meta(base+"_summary.json");
  meta<<"{\n  \"mode\": \""<<mode<<"\",\n  \"normal_bins\": "<<na<<", \"reverse_bins\": "<<nb
      <<", \"common_bins\": "<<common<<",\n  \"normal_only_bins\": "<<na-common
      <<", \"reverse_only_bins\": "<<nb-common<<", \"union_bins\": "<<na+nb-common
      <<",\n  \"reference_histogram\": \"hixya2_sc_rpc_p117 in each field\",\n"
      <<"  \"coordinate_transform\": \"none\", \"histogram_counts_displayed\": false\n}\n";
  const int blue=TColor::GetColor("#0072B2"), red=TColor::GetColor("#D55E00");
  auto* canvas=new TCanvas((std::string("field_overlay_")+mode).c_str(),"Field acceptance comparison",1250,950);
  canvas->SetLeftMargin(.11);canvas->SetRightMargin(.035);canvas->SetBottomMargin(.16);canvas->SetTopMargin(.235);
  auto* frame=new TH2D((std::string("frame_")+mode).c_str(),"",22,-.5,21.5,12,-.5,11.5);
  frame->SetDirectory(nullptr);frame->SetStats(false);
  frame->GetXaxis()->SetTitle("SC slat cluster (2 slats / bin)");
  frame->GetYaxis()->SetTitle("MRPC strip cluster (2 strips / bin)");
  for(auto* axis:{frame->GetXaxis(),frame->GetYaxis()}){
    axis->SetTitleFont(43);axis->SetLabelFont(43);axis->SetTitleSize(27);axis->SetLabelSize(23);axis->SetTitleOffset(1.5);
  }
  frame->GetXaxis()->SetNdivisions(511);frame->GetYaxis()->SetNdivisions(506);frame->Draw("AXIS");
  for(int x=0;x<22;++x)for(int y=0;y<12;++y){
    const bool a=normal[x][y],b=reverse[x][y];
    csv<<x<<','<<y<<','<<a<<','<<b<<','<<(a&&b?"common":a?"normal_only":b?"reverse_only":"neither")<<'\n';
    if(a||b){auto* box=new TBox(x-.5,y-.5,x+.5,y+.5);
      box->SetFillColorAlpha(a&&b?kBlack:a?blue:red,a&&b?.12:.22);box->SetLineStyle(0);box->Draw();}
  }
  for(int x=0;x<=22;++x){auto* l=new TLine(x-.5,-.5,x-.5,11.5);l->SetLineColor(kGray);l->SetLineStyle(3);l->Draw();}
  for(int y=0;y<=12;++y){auto* l=new TLine(-.5,y-.5,21.5,y-.5);l->SetLineColor(kGray);l->SetLineStyle(3);l->Draw();}
  // Broad blue underlay plus thinner dashed vermilion keeps shared edges visible.
  boundary(normal,blue,5,1);boundary(reverse,red,3,2);
  auto* nl=new TLine();nl->SetLineColor(blue);nl->SetLineWidth(5);
  auto* rl=new TLine();rl->SetLineColor(red);rl->SetLineWidth(3);rl->SetLineStyle(2);
  auto* common_box=new TBox();common_box->SetFillColorAlpha(kBlack,.12);common_box->SetLineStyle(0);
  auto* legend=new TLegend(.115,.786,.965,.859);legend->SetNColumns(3);legend->SetBorderSize(0);legend->SetFillStyle(0);
  legend->SetTextFont(43);legend->SetTextSize(23);
  legend->AddEntry(nl,Form("Normal B: %d bins",na),"l");
  legend->AddEntry(rl,Form("Reverse B: %d bins",nb),"l");
  legend->AddEntry(common_box,Form("Common: %d bins",common),"f");legend->Draw();
  TLatex label;label.SetNDC();label.SetTextFont(43);label.SetTextSize(32);
  label.DrawLatex(.11,.948,Form("SC-MRPC acceptance: normal B + reverse B (%s)",mode));
  label.SetTextSize(23);label.DrawLatex(.11,.901,"Both charges | Masks from same-module STS/GTR samples");
  label.SetTextSize(22);label.DrawLatex(.11,.055,Form("Normal only: %d bins   |   Reverse only: %d bins   |   Union: %d / 264 bins",na-common,nb-common,na+nb-common));
  label.SetTextSize(21);label.DrawLatex(.11,.021,std::string(mode)=="narrow"
      ?"Narrow: occupied reference bins only | Identical cluster coordinates | Flow bins excluded"
      :"Wide: one clipped 3-by-3 expansion | Identical cluster coordinates | Flow bins excluded");
  canvas->RedrawAxis();canvas->SaveAs((base+".png").c_str());
  std::cout<<mode<<": normal="<<na<<" reverse="<<nb<<" common="<<common<<" union="<<na+nb-common<<std::endl;
}
}

void matrix_field_overlay(
    const char* normal,
    const char* reverse,
    const char* output) {
  gROOT->SetBatch(kTRUE);style(true,false);gSystem->mkdir(output,kTRUE);
  const auto a=field_overlay::read(normal),b=field_overlay::read(reverse);
  field_overlay::plot(a.wide,b.wide,output,"wide");
  field_overlay::plot(a.narrow,b.narrow,output,"narrow");
}
