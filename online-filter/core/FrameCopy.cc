#include "FrameCopy.hh"

#include "format/NestdaqHeaders.hh"
#include "format/TdcWord.hh"

namespace e88filter {

void CopyKeptWords(const nda::format::TimeFrameView& tf, const std::uint8_t* data, const std::vector<char>& keep,
                   std::vector<std::uint8_t>& out, FrameCopyResult& result) {
  result = FrameCopyResult{};
  out.clear();
  out.reserve(tf.header->length);
  const auto put = [&](const void* p, std::size_t n) {
    const auto* b = static_cast<const std::uint8_t*>(p);
    out.insert(out.end(), b, b + n);
  };
  put(data, tf.header->hLength);
  std::size_t base = 0;
  // The view was parsed from `data`, so the layout is known to be consistent; walk it again for the headers.
  std::size_t pos = tf.header->hLength;
  while (pos < tf.header->length) {
    const auto* stf = reinterpret_cast<const ::SubTimeFrame::Header*>(data + pos);
    const std::size_t stfStart = out.size();
    put(stf, stf->hLength);
    std::size_t hpos = pos + stf->hLength;
    const std::size_t stfEnd = pos + stf->length;
    while (hpos < stfEnd) {
      const auto* hbf = reinterpret_cast<const ::HeartbeatFrame::Header*>(data + hpos);
      const std::size_t hbfStart = out.size();
      put(hbf, hbf->hLength);
      const std::size_t n = (hbf->length - hbf->hLength) / 8;
      const auto* words = reinterpret_cast<const std::uint64_t*>(data + hpos + hbf->hLength);
      const bool closed = n >= 2 && nda::format::HeadOf(words[n - 2]) == nda::format::kHeartbeat1 &&
                          nda::format::HeadOf(words[n - 1]) == nda::format::kHeartbeat2;
      std::uint64_t dropped = 0;  // data words before the delimiter pair that are not written
      for (std::size_t k = 0; k < n; ++k) {
        if (keep[base + k]) {
          std::uint64_t w = words[k];
          if (closed && k == n - 1 && dropped > 0) {
            const std::uint64_t old = w & 0xFFFFF;
            const std::uint64_t now = old >= 8 * dropped ? old - 8 * dropped : 0;
            w = (w & ~std::uint64_t{0xFFFFF}) | now;
            ++result.sizesRewritten;
          }
          put(&w, 8);
          ++result.wordsOut;
        } else if (!closed || k < n - 2) {
          ++dropped;
        }
      }
      result.wordsIn += n;
      reinterpret_cast<::HeartbeatFrame::Header*>(out.data() + hbfStart)->length =
          static_cast<std::uint32_t>(out.size() - hbfStart);
      base += n;
      hpos += hbf->length;
    }
    reinterpret_cast<::SubTimeFrame::Header*>(out.data() + stfStart)->length = static_cast<std::uint32_t>(out.size() - stfStart);
    pos = stfEnd;
  }
  reinterpret_cast<::TimeFrame::Header*>(out.data())->length = static_cast<std::uint32_t>(out.size());
}

}  // namespace e88filter
