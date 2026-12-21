# Localhost tests of the time-frame chain

This page describes the tests that run the time-frame chain on one computer with recorded data, without any board.

[Back to the tools README](../README.md)

If a word on this page is new to you, look it up in the [glossary](../../docs/glossary.md).


## How the tests work

The tests run `nestdaq/scripts/run-timeframe-chain.py --replay` on 127.0.0.1 only.
They start their own Redis and use no board and no DAQ port.
A *replay* feeds sub time frames saved from real boards into the chain instead of reading the boards.

You need an installed NestDAQ (see [nestdaq/README.md](../../nestdaq/README.md)).

Each test makes a throw-away *prefix*: a directory laid out like an installed NestDAQ.
Its entries link to an installed NestDAQ prefix (`--real-prefix`, default `$NESTDDAQ_PREFIX`).
The test replaces one device program in it, so nothing in the installed prefix is changed.

The streaming and gated senders that some tests need (`--sender`) are test devices built separately.
They are not in this repository.


## Prepare the inputs

The tests need two options:

- `--inputs` is a replay input directory, with `receiver.txt` and `hrtdc.txt`, made by `replay_timeframe_inputs.py`.
- `--sources` takes the data source names of the setup file.

In the commands below, `<TimeFrameBuilder>` and `<FileSink>` are the device programs to test, and `<new-dir>` holds the replay inputs.

Make the replay input directory from saved per-board files:

```bash
python3 tools/replay_timeframe_inputs.py <receiver-file> <hrtdc-file> --out <new-dir>
```

`<receiver-file>` and `<hrtdc-file>` are saved files of the trigger receiver and of one HR-TDC board.
`<new-dir>` must not exist yet.
It extracts the STF messages as replay input for `nestdaq/scripts/run-timeframe-chain.py --replay`.

After a replay, check the output against those inputs byte by byte:

```bash
python3 tools/verify_timeframe_replay.py <output-file> --expected <new-dir>/expected.json --json <result.json>
```


## Test a rejected metric write

`tfb_metric_dup_test.py` asks: does a TimeFrameBuilder survive a rejected metric write?

A metric is a performance number, such as a rate, that a device writes into a Redis TimeSeries key, a list of values over time.

The test writes future points into the TimeSeries key of the TimeFrameBuilder.
Then the next writes of the TimeFrameBuilder are refused.
`--mode second|ms` chooses whether the future points are written every second or every millisecond.

```bash
python3 tools/tfb_metric_dup_test.py --tfb <TimeFrameBuilder> --mode second --inputs <new-dir> --sources <receiver> <hrtdc> --out <out-dir>
```


## Test recovery after a stall

`tfb_stream_test.py` asks: does a TimeFrameBuilder recover after a stall?

It streams sub time frames from every source on a shared clock.
It can stop the FileSink for a while (`--stall-at`, `--stall-for`), or start a source late (`--offset`).

It prints, per second, the intake and the incomplete time frames.

```bash
python3 tools/tfb_stream_test.py --tfb <TimeFrameBuilder> --sender <StfStreamSender> --inputs <new-dir> --sources <source> ... --out <out-dir>
```


## Test the boundary between runs

`run_boundary_test.py` asks: do time frames stay in the file of their own run across STOP and RUN?

It plays the run-control sequence: pre-run, RUN, post-run, pre-stop, STOP, post-stop.
It uses the hooks of the checkout given by `--e88daq`; a *hook* is a command that run control executes at one of these steps.
Optionally the FileSink is stalled (`--stall`).

It checks every run file for whole time frames, fragments, the trailer, and time frame IDs from before the run.

```bash
python3 tools/run_boundary_test.py --e88daq <checkout> --filesink <FileSink> --tfb <TimeFrameBuilder> --sender <StfGatedSender> --inputs <new-dir> --sources <source> ... --out <out-dir>
```
