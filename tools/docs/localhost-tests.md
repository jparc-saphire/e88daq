# Localhost tests of the time-frame chain

This page describes the tests that run the time-frame chain on one computer with recorded data, without any board.

[Back to the tools README](../README.md)

They run `nestdaq/scripts/run-timeframe-chain.py --replay` on 127.0.0.1 only (their own Redis, no board, no DAQ port), with a throw-away
prefix that links to an installed NestDAQ prefix (`--real-prefix`, default `$NESTDDAQ_PREFIX`) and replaces one device binary. `--inputs`
is a replay input directory (`receiver.txt`, `hrtdc.txt`, from `replay_timeframe_inputs.py`), and `--sources` the data source names of the
setup file. The streaming and gated senders that some tests need (`--sender`) are test devices built separately; they are not in this
repository.

- `tfb_metric_dup_test.py` — does a TimeFrameBuilder survive a rejected metric write? Writes future points into its Redis TimeSeries key so
  that its next writes are refused (`--mode second|ms`).
- `tfb_stream_test.py` — does a TimeFrameBuilder recover after a stall? Streams sub time frames from every source on a shared clock and can
  stop the FileSink for a while (`--stall-at`, `--stall-for`) or start a source late (`--offset`). Prints the intake and the incomplete
  time frames per second.
- `run_boundary_test.py` — do time frames stay in the file of their own run across STOP and RUN? Plays the run-control sequence (pre-run,
  RUN, post-run, pre-stop, STOP, post-stop) with the hooks of the checkout given by `--e88daq`, optionally with a stalled FileSink
  (`--stall`), and checks every run file for whole time frames, fragments, the trailer, and time frame IDs from before the run.
