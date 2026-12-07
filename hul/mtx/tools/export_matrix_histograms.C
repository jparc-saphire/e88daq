// Export the six charge/tracking SC x MRPC TH2 histograms (22 x 12 unit bins) without changing their bins.
// Writes histogram-bins.csv and histogram-summary.csv to the output directory, the input of prepare_reverse_matrix.py.
//   root -l -b -q 'hul/mtx/tools/export_matrix_histograms.C("<histograms.root>", "<output dir>")'
#include <TFile.h>
#include <TH2.h>
#include <TSystem.h>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <stdexcept>
#include <string>

void export_matrix_histograms(const char* input, const char* output) {
  TFile file(input, "READ");
  if (file.IsZombie()) throw std::runtime_error("Cannot open ROOT input");
  gSystem->mkdir(output, kTRUE);
  std::ofstream bins(std::string(output)+"/histogram-bins.csv");
  std::ofstream sums(std::string(output)+"/histogram-summary.csv");
  bins << "histogram,sc_cluster,mrpc_cluster,count\n" << std::setprecision(17);
  sums << "histogram,charge,tracking,nx,ny,xmin,xmax,ymin,ymax,entries,regular_sum,flow_sum,occupied_bins,mean_x,mean_y\n" << std::setprecision(17);
  const char* keys[] = {"hixy_sc_rpc_p117", "hixyp_sc_rpc_p117", "hixym_sc_rpc_p117",
      "hixya2_sc_rpc_p117", "hixypa2_sc_rpc_p117", "hixyma2_sc_rpc_p117"};
  const char* charge[] = {"all", "positive", "negative"};
  for (int k=0; k<6; ++k) {
    auto* h=dynamic_cast<TH2*>(file.Get(keys[k]));
    if (!h || h->GetNbinsX()!=22 || h->GetNbinsY()!=12 ||
        h->GetXaxis()->GetXmin()!=-.5 || h->GetXaxis()->GetXmax()!=21.5 ||
        h->GetYaxis()->GetXmin()!=-.5 || h->GetYaxis()->GetXmax()!=11.5)
      throw std::runtime_error("Missing histogram or unexpected axes");
    for (int i=1; i<=23; ++i)
      if (h->GetXaxis()->GetBinLowEdge(i)!=i-1.5) throw std::runtime_error("Nonunit X bins");
    for (int j=1; j<=13; ++j)
      if (h->GetYaxis()->GetBinLowEdge(j)!=j-1.5) throw std::runtime_error("Nonunit Y bins");
    double flow=0; int occupied=0;
    for (int i=0; i<=23; ++i) for (int j=0; j<=13; ++j) {
      const double count=h->GetBinContent(i,j);
      if (!std::isfinite(count) || count<0) throw std::runtime_error("Invalid count");
      if (i==0 || i==23 || j==0 || j==13) {flow+=count; continue;}
      bins << keys[k] << ',' << i-1 << ',' << j-1 << ',' << count << '\n';
      occupied+=count>0;
    }
    sums << keys[k] << ',' << charge[k%3] << ',' << (k>=3 ? "same_module" : "none")
         << ",22,12,-0.5,21.5,-0.5,11.5," << h->GetEntries() << ',' << h->Integral()
         << ',' << flow << ',' << occupied << ',' << h->GetMean(1) << ',' << h->GetMean(2) << '\n';
  }
}
