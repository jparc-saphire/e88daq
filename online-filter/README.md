# online-filter

Online filters of the E88 DAQ: they choose which time frames (TF) to keep. Data decoding uses `core/format` of the
online analyzer (`../online-analyzer`), and the parameters (detector definition, channel map, settings) are the common
E88 parameter files read by its `experiments/e88/Params`, so that the filter, the online analyzer and the offline
analysis see the same channels. Nothing here needs ROOT or FairMQ.

Every filter always mixes in an **unbiased prescale**: one TF out of N is kept by input position (by run and TF hash for `b2tt-sc-qa`), without
looking at its content, and marked as such. The prescaled TFs form an unbiased sample (for example to measure the
efficiency of the filter). There is no setting without a prescale.

## Plain prescale filter (`e88-prescale-filter`)

Keeps one TF out of N by its position in the input (index mod N = offset), without reading its content and without
parameters. Same options, outputs (`OUTPUT`, `.marks.tsv`, `.summary.json`) and FileSink form as the SC filter below;
it is the same program with `--kind prescale` as default (`e88-sc-filter --kind prescale` does the same).

```bash
build/online-filter/bin/e88-prescale-filter --input run000123.dat --output run000123_ps.dat --prescale 100
```

## SC coincidence filter (`e88-sc-filter`)

A TF is kept when one SC counter has a leading edge on the up side (side 0) and one on the down side (side 1) within
the pair window. A counter is one segment of one SC module and layer of the detector definition: SC1 and SC2 are
separate modules, so the up side of SC1 and the down side of SC2 never make a pair. All front-end modules of the TF
are used, with times relative to the TF's heartbeat frame (frame distance × 524288 ns + TDC × LSB). A pair split
between two TFs is not seen (about window / frame length of the pairs, 1e-4 for 50 ns). Payload words of the B2TT
records (`b2tt_data_type`) are not read as TDC words.

The file version reads a FileSink file and writes a FileSink file of the same form: the input header, the kept TFs
unchanged, and the input trailer. Every program that reads the input reads the output.

```bash
cmake -S online-filter -B build/online-filter && cmake --build build/online-filter -j
ctest --test-dir build/online-filter
build/online-filter/bin/e88-sc-filter --input run000123.dat --output run000123_sc.dat \
    --prescale 100 --param <e88param>/2026nov/index.txt
```

- `--prescale N` (required, N ≥ 1) and `--prescale-offset K` select the prescaled TFs: input index mod N = K.
- The window is `sc_pair_window` and the LSB `tdc_lsb_ns` of the settings; `--window` and `--tdc-lsb-ns` override them.
  `--sc-modules 0,1` limits the SC modules (default: every SC plane with two sides).
- The run number for the parameter index is taken from the FileSink header (`--run` overrides it).
- A TF that cannot be parsed is kept and counted (`malformed_kept`): the filter never drops what it cannot judge.
- Outputs are never overwritten. Next to the output:
  - `OUTPUT.marks.tsv`: one line per kept TF — input index, time frame id, output index, reasons (`sc`, `prescale`,
    `malformed`, comma separated), number of SC counters with a pair, module and segment of the first one.
    The unbiased sample is the lines with `prescale`, whatever the other reasons.
  - `OUTPUT.summary.json`: parameters used (path and SHA-256 of each file), window, prescale, and the counts
    (received, kept, `sc_pass`, `prescaled`, `prescale_only`, `malformed_kept`, SC leading edges, bytes).

## SC and MRPC coincidence filter (`e88-sc-filter --kind sc-mrpc`)

A TF is kept when all of this holds:

1. an SC counter (one segment of an SC module and layer with two sides) has a two-ended pair: a leading edge of the up side
   and one of the down side within `sc_pair_window`;
2. an MRPC counter (one segment) has a pair within `mrpc_pair_window`;
3. the mean time of an MRPC pair minus the mean time of an SC pair is in `e88sw_mrpc` (low, high; -50 and 50 ns in the
   2026Nov settings).

The counters of a detector are ORed: step 3 takes any SC pair and any MRPC pair (SC-OR and MRPC-OR), also from different
segments. Pairs are made as in the online analyzer: each up edge takes the nearest unused down edge within the window. All
front-end modules of the TF are read, with times relative to the TF's heartbeat frame; no other window is applied; a
coincidence split between two TFs is not seen. The unbiased prescale is mixed in as for the other filters.

```bash
build/online-filter/bin/e88-sc-filter --kind sc-mrpc --input run000123.dat --output run000123_sc-mrpc.dat \
    --prescale 100 --param <e88param>/2026nov/index.txt [--sc-mrpc-window -50,50]
```

- `--window NS` (SC pair), `--mrpc-window NS` (MRPC pair) and `--sc-mrpc-window LO,HI` override the settings; without
  `--sc-mrpc-window` the settings need `e88sw_mrpc`, otherwise the filter does not start. A parameter set with no SC or no
  MRPC plane with two sides or mapped channels does not start it either.
- The marks have the last columns `mrpc_pairs` and `sc_mrpc_coincidences`; `sc_counters` holds the number of SC pairs, the
  reason is `sc-mrpc` (with `prescale` when the TF was also prescaled). The summary adds the windows, `sc_counters`,
  `mrpc_counters`, `sc_mrpc_pass`, `sc_pairs` and `mrpc_pairs`.

## SC and MRPC coincidence filter, paired hits only (`e88-sc-filter --kind sc-mrpc-pairs`)

The same decision as `--kind sc-mrpc` (same options, marks and summary fields; output suffix `_sc-mrpc-pairs`), and the time frames kept
because of the coincidence are written **rewritten**: the SC and MRPC hits that formed no two-ended pair are removed.

- Pairs are made as in the decision, with `sc_pair_window` and `mrpc_pair_window`, in every SC and MRPC counter of the time frame,
  whether or not the pair is part of the SC-MRPC coincidence. A leading edge of an SC or MRPC counter side that is in no pair is
  removed, and so is the trailing edge of the same channel that belongs to it. The words of a frame are not in time order (the
  firmware without ToT writes the leading edges of a channel first and its trailing edges after them), so the edges of a channel
  are put in time order first, and a trailing edge goes with the latest leading edge before it that has no trailing edge yet. A
  trailing edge with no leading edge before it in the time frame is removed too. Edges in a heartbeat frame without a heartbeat
  word cannot be placed in time and are kept.
- Everything else is kept: the hits of the other detectors, the heartbeat delimiters and every header (their lengths are
  recomputed). The transferred size in the second delimiter (the bytes of the data words before the delimiter pair) is reduced
  by the bytes removed, so a reader that checks it against the words of the frame finds them consistent; the generated size is
  not changed.
- The prescaled time frames (the unbiased sample), and time frames that cannot be parsed, are written whole.
  The pruned time frames are a biased sample and must not be mixed with them in a rate estimate.
- The summary adds `pruned_frames` and `pruned_leading_kept`, `pruned_leading_dropped`, `pruned_trailing_kept` and `pruned_trailing_dropped`
  (summed over the pruned time frames). The device sends a pruned time frame as one message.

## Trigger filter (`e88-sc-filter --kind trigger`)

A TF is kept when the E88 trigger has a leading edge in it: any channel of the detector definition's plane `TRIG` of module 0
and layer 0 (in the 2026Nov parameters segment 0, Trigger PS OR A, and segment 1, Trigger PS OR B, so a hit of either keeps the
TF). The prescaled triggers and the clocks (other layers of `TRIG`) are not the trigger. All front-end modules of the TF are
read and no time window is applied; payload words of B2TT records are not read as TDC words. The unbiased prescale is mixed in
as for the SC filter, so the filter without the trigger and this one are comparable on the same data.

```bash
build/online-filter/bin/e88-sc-filter --kind trigger --input run000123.dat --output run000123_trig.dat \
    --prescale 100 --param <e88param>/2026nov/index.txt [--trigger-segments 0,1]
```

- `--trigger-segments LIST` limits the segments of the plane (default: every mapped segment); it must be in the plane.
- A TF that has no trigger edge but its event in the next or previous TF is not seen (the same split as for the SC pair,
  about the distance between the trigger and the SC mean time over the frame length).
- When the parameters of the run have no mapped `TRIG` channel (the run series before the trigger was wired) the filter does
  not start: the error says so.
- The marks have a last column `trigger_edges` (the leading edges of the trigger channels in the TF); the reason is `trigger`
  (with `prescale` when the TF was also prescaled). The summary adds `trigger_channels`, `trigger_segments`, `trigger_pass` and
  `trigger_leading_edges`.

## E16 trigger and SC coincidence filter (`e88-sc-filter --kind e16-sc`)

A TF is kept when an SC pair (the two sides of one SC counter within the pair window, as for the SC filter; any counter of SC1
or SC2) and a leading edge of the E16 trigger accept are in it with `t(SC pair) - t(accept)` inside the E16-SC window. The accept
is the plane `TRIG` of module 0 and layer 3 of the detector definition (in the 2026Nov parameters, the accept cabled
to the HR-TDC next to the MR clock). The E16 trigger decision comes after the particle, so the window is at negative values (about
-1.9 us). All front-end modules of the TF are read; payload words of B2TT records are not read as TDC words. The unbiased prescale
is mixed in as for the other filters.

```bash
build/online-filter/bin/e88-sc-filter --kind e16-sc --input run000123.dat --output run000123_e16-sc.dat \
    --prescale 100 --param <e88param>/2026nov/index.txt --e16-sc-window -2100,-1700
```

- `--e16-sc-window LO,HI` gives the window [ns]; without it the filter takes `e16_sc LO HI` of the settings, and without both it
  does not start. Set the window from the peak of `e88-e16-sc-scan` (below).
- `--window NS` and `--tdc-lsb-ns` as for the SC filter (default `sc_pair_window` and `tdc_lsb_ns` of the settings).
- When the parameters of the run have no accept plane or no mapped accept channel, the filter does not start: the error says so.
- A coincidence whose SC pair and accept fall in two TFs is not seen (about the window position over the frame length, 0.4% for 2 us).
- The marks have two more columns, `e16_accepts` and `e16_sc_coincidences` (accepts with an SC pair in the window); the reason is
  `e16-sc`, and the column `sc_counters` holds the SC pairs of the TF. The summary adds `e16_sc_window_ns`, `accept_plane`,
  `accept_channels`, `sc_counters`, `sc_channels`, `e16_sc_pass`, `e16_accepts` and `e16_sc_coincidences`. Output suffix `_e16-sc`.

## B2TT-timed SC filter (`e88-sc-filter --kind b2tt-sc`)

Keeps the time frames with an SC pair (SC-OR) in a gate around the time of an E16 physics trigger predicted from its B2TT record,
and before that prediction is ready decides as `sc-mrpc-pairs` (SC and MRPC coincidence, unpaired SC and MRPC hits removed).

Each B2TT trigger record (format v2, time valid, trigger type 0 by default) carries the E16 time stamp `ts` and the E88 time at
which the record was made, `t`, 0 to about 10 us after the trigger. With the E88 ns per E16 tick (`--b2tt-slope`, the same for
every run of a setup), `r = t - slope * ts` is the record delay plus a constant; its lower edge, the minimum over the last
`--b2tt-records` records, is the delay of the earliest records. The base of a record is `slope * ts + minimum`, and the time frame
passes when `t(SC pair) - base` is in `--b2tt-sc-gate LO,HI`. The prediction of a record uses the records before it only.

- The calibration runs across spills: the E16 time stamp and the E88 frames are continuous, and a slope fixed to 1e-7 keeps the
  lower edge within tens of ns from one spill to the next. It restarts after a gap between records longer than
  `--b2tt-reset-gap-s` (default 60 s; 0: never) and, with `--b2tt-reset-per-spill`, at every spill. Until `--b2tt-records` records
  have been seen since the start or a restart, the time frames are decided as `sc-mrpc-pairs` (marks reason `sc-mrpc`, pruned
  output); after that by the gate (reason `b2tt-sc`). In both cases the SC and MRPC hits without a partner are removed from the
  output, as in `sc-mrpc-pairs`; the other hits and the records are kept. The records of every time frame are read in both cases.
- Several filter devices side by side (`--filter-workers N`) each see about 1/N of the records and calibrate on their own. The
  lower edge needs a few hundred records per device.
- The ratio of the two clocks drifts slowly (seen: 20 to 90 ns per second, different from run to run), so with a fixed slope the
  minimum over the records lags behind the edge by the drift over the time those records span: with 10 devices that is
  2.5 to 5 s, and the base came 20 to 200 ns early depending on the run, with a spread of about ±200 ns. With
  `--b2tt-drift-blocks B` the records are also cut into blocks of `--b2tt-records` records, a straight line is fitted through
  the minima of the last B blocks (from two blocks on) and the minimum is taken relative to that line. With B = 8 the base
  follows the edge within about 20 ns (rms) in the same runs. A block minimum that moves by more than `--b2tt-jump-ns`
  (default 2000 ns) from the one before (a step of a clock) starts the fit again; the fitted drift is kept over the restarts
  of the calibration.
- A trigger whose record is in the next time frame (record delay plus the distance of the gate, about 1% of the triggers) is not
  seen. Records of other trigger types and records without a valid E88 time are not used.
- Options: `--b2tt-slope X`, `--b2tt-records N`, `--b2tt-sc-gate LO,HI` (defaults `b2tt_slope`, `b2tt_records`, `b2tt_sc` of the
  settings; without them the filter does not start), `--b2tt-reset-gap-s S`, `--b2tt-reset-per-spill`, `--b2tt-trigger-type T`,
  `--b2tt-drift-blocks B` (default 0 for this kind: fixed slope), `--b2tt-jump-ns NS`, and the `sc-mrpc` windows for the time
  frames before the calibration. The settings need `b2tt_data_type`.
- The marks have the columns `b2tt_ready` (1: decided by the gate), `b2tt_records` and `b2tt_coincidences`. The summary adds the
  calibration options, `b2tt_ready_frames`, `b2tt_warmup_frames`, `b2tt_pass`, `b2tt_trigger_records`, `b2tt_predicted`,
  `b2tt_coincidences`, `b2tt_resets`, `b2tt_drift_ns_per_s` (the fitted drift at the end), `b2tt_jumps`, `b2tt_records_kept`
  and `b2tt_records_kept_fraction` (records in the time frames written, of all records), and the `sc-mrpc-pairs` fields (`pruned_*` count the frames of both kinds). Output suffix `_b2tt-sc`.

```bash
build/online-filter/bin/e88-sc-filter --kind b2tt-sc --input run000123.dat --output run000123_b2tt-sc.dat --prescale 100 \
    --param <e88param>/2026nov/index.txt --b2tt-slope 8.0003242 --b2tt-records 500 --b2tt-sc-gate -1250,-950
```

## B2TT with timing and whole-frame samples (`b2tt-sc-qa`)

This opt-in mode uses the same B2TT calibration and warm-up logic. Supply the slope from the settings or the command line.
The defaults for this mode are 500 records, the drift fit with 8 blocks, a gate of [−1150, −1000] ns (with
`--b2tt-drift-blocks 0`: [−1500, −950] ns), SC and MRPC decision windows of 10 and 16 ns, and a warm-up coincidence interval
of [−5, 20] ns. With the drift fit, the SC pairs that come with the E16 triggers make a peak at −1060 ns from the base, about
50 ns wide, in runs where E16 triggers on the E88 trigger and in runs where it does not (there on top of a broader part from
about −1300 to −800 ns); the gate holds the peak with three times the spread of the base on each side. Explicit window and record options take precedence, including options
passed at session start when changing the kind between runs. Check the effective settings in the summary.

```bash
build/online-filter/bin/e88-sc-filter --kind b2tt-sc-qa --input run000123.dat --output qa.dat \
    --prescale 100 --param <e88param>/2026nov/index.txt --b2tt-slope 8.0003242
build/online-filter/bin/e88-b2tt-timing qa.dat.marks.tsv.timing.bin > triggers.tsv
```

- In selected TFs keep every leading edge with any opposite end within the storage window. This includes multiple
  partners. SC storage uses the larger of 30 ns and the SC decision window. MRPC uses its decision window.
  Trailing edges follow their leading edges as for `sc-mrpc-pairs`.
- A prescaled TF is **always whole**, even if it also passes a coincidence. It is written once. Select it by
  `SplitMix64((run << 32) | tfId) % N == offset` using one increment and mix. N=100 gives about 1%.
  Worker assignment does not enter the hash. Repeated TF ids in one run get the same decision.
- Each worker writes `MARKS.timing.bin` next to its marks. All integers are little endian. The eight ASCII bytes
  `B2TTQA01` and the uint64 run number precede one entry per received TF. Each entry starts with four uint32 values
  (TF id, input bytes, output bytes including zero for rejection, record count shifted left by eight bits OR flags).
  Bits 0 through 5 indicate sample, ready at start, B2TT pass, warm-up coincidence, malformed input and pruning.
  Each calibration trigger follows as its five original uint64 words, in input order. Malformed TFs have no records.
- The timing reader emits one TSV row per calibration trigger. Check its totals against `received`, `kept` and
  `b2tt_trigger_records` in the summary to detect missing whole entries. For matching, require valid timestamps and IDs.
  Merge workers in TF order accounting for wrap. Preserve the record frame number separately from the enclosing TF id.
  Check for a summary error, failed sends and missing upstream frames before interpreting the result.
- `e88-b2tt-gate-scan` places the gate from an output of this mode. It replays the calibration from the timing file (the
  records of every input time frame of the worker, so the bases are those of the worker online, with the calibration options
  given), reads only the whole-frame samples from the data file (their offsets follow from the output sizes in the timing file)
  and writes, per predicted record, t(T1) − base of the nearest T1 edge and every t(SC pair) − base in the scan range:

```bash
build/online-filter/bin/e88-b2tt-gate-scan --param <e88param>/2026nov/index.txt --run 123 --drift-blocks 8 \
    run000123_b2tt-sc-qa-w1.dat run000123_b2tt-sc-qa-w1.marks.tsv.timing.bin scan-w1
```

## B2TT with time windows (`b2tt-sc-win`)

The selection of `b2tt-sc-qa` (calibration, gate, warm-up, hashed whole-frame samples, timing file and its defaults), with a
smaller output: a time frame kept for B2TT-SC or SC-MRPC keeps only the TDC edges inside time windows.

```bash
build/online-filter/bin/e88-sc-filter --kind b2tt-sc-win --input run000123.dat --output win.dat \
    --prescale 100 --param <e88param>/2026nov/index.txt --b2tt-slope 8.0003242
```

- Windows, relative to:
  - the base of each predicted record of the time frame: `--window-b2tt LO,HI`, default [−2000, 500] ns. It holds the
    SC pair of the gate and the E88 trigger (T1) when E16 triggers on it: in runs where it did, with the drift fit, T1 came
    857 ns before the base (68% between −883 and −835 ns), and the SC pairs of the trigger 1060 ns before it;
  - the time of each record without a prediction (warm-up, after a reset): `--window-record LO,HI`, default
    [−11000, 500] ns. A record comes 0.85 to 10.45 us after its trigger, so this window holds the trigger from the record
    time alone;
  - the SC pair of each SC-MRPC coincidence (warm-up decision): `--window-sc-mrpc LO,HI`, default [−1000, 1000] ns.
  The windows of every record of the time frame are used, not only of those with an SC pair in the gate.
- A leading edge is kept inside a window [LO, HI]; a trailing edge inside [LO, HI + T] with `--window-trailing T`, default
  500 ns, so the trailing edge that gives the time over threshold of a leading edge near the end is kept. Overlapping windows
  are merged; no word is written twice.
- The E88 trigger (TRIG module 0, layer 0) and the MR clock (TRIG module 0, layer 2) keep all their edges. Words that are not
  TDC edges (delimiters, throttling words, the records of the receiver board, the words of modules that are not HR-TDC) are
  kept. The header lengths and the transferred size of the second delimiter are rewritten as above.
- A prescaled time frame is whole. A window that reaches past the time frame keeps only the edges of this time frame.
- The marks add the columns `windows` (after merging), `words_in` and `words_kept`. The summary adds the window options
  (`window_b2tt_ns`, `window_record_ns`, `window_sc_mrpc_ns`, `window_trailing_ns`, `window_whole_planes`), the sums over the
  windowed frames (`windowed_frames`, `windows`, `windowed_words_in`, `windowed_words_out`, `windowed_leading_kept`,
  `windowed_leading_dropped`, `windowed_trailing_kept`, `windowed_trailing_dropped`, `windowed_whole_edges`,
  `delimiter_sizes_rewritten`) and `b2tt_t1_residual_ns`: for every predicted record of every time frame, the nearest T1
  leading edge within 5 us of the base, as t(T1) − base (n, mean, rms and the 1, 5, 50, 95, 99% quantiles). When E16
  triggers on T1 it measures the precision of the prediction; otherwise T1 is unrelated and the residual is flat.
- Output suffix `_b2tt-sc-win`.

## E16 accept-SC time distribution (`e88-e16-sc-scan`)

An analysis helper, built with the other tools but not installed. It reads a FileSink file, forms the SC pairs and finds the accept
edges as the `e16-sc` filter does, and histograms `t(SC pair) - t(accept)` of every accept with every SC pair within the range of the
same TF. The particle that made the E16 trigger shows as a peak (about -1.9 us) on a flat chance background; the window of the filter
is set around it.

```
build/online-filter/bin/e88-e16-sc-scan --input run000123.dat --param /path/to/index.txt --output e16scan123
```

Options: `--run N` (default: the FileSink header), `--sc-pair-ns`, `--tdc-lsb-ns` (default: the settings), `--range-ns` (default 5000),
`--bin-ns` (default 1), `--accept-plane DETECTOR,MODULE,LAYER` (default `TRIG,0,3`), `--max-frames`. Output files: `<prefix>.dt.csv`,
`<prefix>.gap.csv` (time from one accept to the next in the same TF, 10 ns bins up to 100 us, for double pulses and the dead time) and
`<prefix>.json` (counts: TFs, TFs with an accept, accepts, SC pairs).

## SC-MRPC time distributions (`e88-sc-mrpc-scan`)

An analysis helper, built with the other tools but not installed. It reads a FileSink file (a raw run file or the output of a filter) and
forms an SC pair and an MRPC pair from the two sides of each counter as the filters do (each side-0 leading edge takes the nearest unused
side-1 edge within the pair window; the pair time is the mean of the two edges). Within every time frame it then takes each SC pair with
each MRPC pair within the range and histograms `t(MRPC pair) - t(SC pair)`. A time-correlated signal shows as a peak on a flat chance
background; the sidebands give the background. No time-walk, offset or position correction is applied.

```
build/online-filter/bin/e88-sc-mrpc-scan --input run000123.dat --param /path/to/index.txt --output scan123
```

Options: `--sc-pair-ns`, `--mrpc-pair-ns` (default 50), `--range-ns` (default 200), `--bin-ns` (default 2), `--tdc-lsb-ns`, `--b2tt-type`
(default 43), `--max-frames`. Output files: `<prefix>.dt.csv` (0.5 ns bins), `<prefix>.cube.u32` (little-endian uint32, dt bin slowest, then SC
counter, then MRPC counter), `<prefix>.tot.csv` (side sum of the SC raw ToT against the dt bin) and `<prefix>.json` (the axes and counters).
It reads the file only and handles about 700 time frames per second per process.

## In the DAQ chain (`e88-sc-filter-device`)

The FairMQ device makes the same decision (`core/ScFilterRun`, `--kind sc` by default, `--kind sc-mrpc`, `--kind sc-mrpc-pairs`, `--kind e16-sc`, `--kind b2tt-sc`, `--kind b2tt-sc-qa`, `--kind trigger` or `--kind prescale`; `--mrpc-window`, `--sc-mrpc-window`, `--e16-sc-window`, the `--b2tt-*` options and `--trigger-segments` as above; the device takes `--option=VALUE`) on time frames
received from a channel and sends the resulting time frames to its output channel. It is built when FairMQ is found:

```bash
cmake -S online-filter -B build/online-filter -DCMAKE_PREFIX_PATH=<nestdaq prefix> && cmake --build build/online-filter -j
```

`nestdaq/scripts/run-timeframe-chain.py --sc-filter-prescale N --e88-param INDEX` (or `run-control/daqctl.py run` with the same
options) connects it to the `dqm` side output of the TimeFrameBuilder, with a second FileSink writing `runXXXXXX_sc.dat` next to the
run file; the run file is written as before. `--prescale-filter N` does the same with the plain prescale and writes `runXXXXXX_ps.dat`.
One side-output filter per session. The TimeFrameBuilder sends to `dqm` only when the filter can take the time frame and skips
it otherwise, so the filter never holds up the run file; compare `received` in the summary with the time frames of the run file.

- The run number is the NestDAQ run number (property `run_number`, as for the FileSink); the parameters are read for it at every RUN.
- The launcher gives the windows to every filter device of the session with `--filter-sc-pair-window NS` (`--window`),
  `--filter-mrpc-pair-window NS` (`--mrpc-window`), `--filter-sc-mrpc-window=LO,HI` (`--sc-mrpc-window`; the equal sign keeps a
  negative LO from being read as an option), `--filter-e16-sc-window=LO,HI` (`--e16-sc-window`), `--filter-b2tt-sc-gate=LO,HI`,
  `--filter-b2tt-slope X` and `--filter-b2tt-records N` (`--b2tt-sc-gate`, `--b2tt-slope`, `--b2tt-records`); without them the device
  takes `sc_pair_window`, `mrpc_pair_window`, `e88sw_mrpc`, `e16_sc`, `b2tt_sc`, `b2tt_slope` and `b2tt_records` of the settings. The windows used are in the summary of every run and in the session report (`side_filter.windows`).
- Options: `--prescale N` (required), `--prescale-offset`, `--window`, `--tdc-lsb-ns`, `--sc-modules`, `--e88-param` (or
  `--e88-detector-def`, `--e88-channel-map`, `--e88-settings`), `--marks-dir` (required).
- At every STOP it writes `<marks-dir>/runXXXXXX_sc.marks.tsv` (`_ps` for the plain prescale) and `runXXXXXX_sc.summary.json` (as the file version, plus `send_failed`).
  If the parameters cannot be read for the run, it logs the error, sends nothing and writes the error in the summary.
- `--run-settings FILE` is read at every RUN (`core/RunSettings`): lines `kind sc|sc-mrpc|sc-mrpc-pairs|e16-sc|b2tt-sc|b2tt-sc-qa|b2tt-sc-win|trigger|prescale|off` and `prescale N` replace the start
  options for that run, so the filter can be changed between runs without restarting the session. `off` keeps nothing in the run.
  A file that cannot be read is an error of that run (nothing is sent). The summary records the kind and N used (`"filter": "off"` for off).
  `--suffix S` keeps the names `runXXXXXX_S.*` for every run whatever the kind (the side-output FileSink is started with one suffix);
  the launcher gives the suffix of the session and `<output>/run-settings.txt`.

Planned: the main line (TimeFrameBuilder → filter → FileSink, only the filtered file), after the side output has been compared with
the full data in real runs; it needs the approval of the experiment's owner.
