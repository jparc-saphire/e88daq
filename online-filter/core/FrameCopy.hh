// Copies a parsed time frame without some of its words. The lengths of the time frame, sub time frame and heartbeat frame
// headers are rewritten, and so is the transferred size of the second heartbeat delimiter (the bytes of the data words before
// the delimiter pair), so that a reader that checks it against the words of the frame finds them consistent.
// This file depends on neither ROOT nor FairMQ.
#pragma once

#include <cstdint>
#include <vector>

#include "format/Frames.hh"

namespace e88filter {

struct FrameCopyResult {
  std::uint64_t wordsIn = 0, wordsOut = 0;  // words of the heartbeat frames (delimiters included)
  std::uint64_t sizesRewritten = 0;         // second delimiters whose transferred size was changed
};

// `keep` has one entry per word of the heartbeat frames of `tf` (parsed from `data`), in the order of the frames; the
// delimiter pair that closes a frame must be kept. The generated size of the delimiter is not changed.
void CopyKeptWords(const nda::format::TimeFrameView& tf, const std::uint8_t* data, const std::vector<char>& keep,
                   std::vector<std::uint8_t>& out, FrameCopyResult& result);

}  // namespace e88filter
