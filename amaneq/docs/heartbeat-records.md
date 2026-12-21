# Missing and duplicated heartbeat-frame records

This page explains how to count heartbeat-frame records that are missing or duplicated in a recorded run file, and how to show the counts in the scaler monitor.

[Back to the AMANEQ README](../README.md).
For words such as *heartbeat frame (HBF)*, *FileSink*, *FEM* or *prescale*, see the [glossary](../../docs/glossary.md).


## Why a separate observer

The UDP scaler snapshot contains the instantaneous heartbeat count/frame number, not dedicated lost/duplicate HBF counters.
The UDP scaler snapshot is the reading of the [scaler monitor](scaler-monitor.md), which the boards answer over UDP.
It cannot establish which HBFs the DAQ received between snapshots.

A separate data-side observer reads the recorded data instead.
It uses the pinned online analyzer's `core/format`; the decoding is not reimplemented here.


## Build and run the observer

This reads one file and needs no board.

```sh
cmake -S amaneq/monitor -B <build-directory>
cmake --build <build-directory>
python3 amaneq/monitor/heartbeat_monitor.py --reader <build-directory>/amq-heartbeat-ids \
  --input <explicit-unfiltered-filesink-file> --unfiltered-input --output <heartbeat-diagnostics.json>
```

The placeholders are:

- `<build-directory>`: a new directory for the build of the reader `amq-heartbeat-ids`.
- `<explicit-unfiltered-filesink-file>`: a run file written by the FileSink, not by an online filter.
- `<heartbeat-diagnostics.json>`: the output, a JSON snapshot.

`--unfiltered-input` confirms that the input has no deliberate HBF prescale or filtering.


## Choose the input

The observer never discovers files automatically or connects to a live DAQ socket.

Start a new observer for each run/file; no continuity is inferred across runs.

Do not use prescaled or filtered inputs: deliberate removal would look like missing HBFs.

A fully absent FEM also needs observation-age monitoring; no terminal-loss estimate is made.


## Watch a growing file

Add `--follow` to watch the same growing file.
Do this only after coordinating its disk/CPU load with the DAQ operator.


## Show the counts in the scaler monitor

Set `heartbeat_diagnostics` in the scaler collector configuration to the atomic JSON snapshot path.
Atomic means that the file is replaced in one step, so a reader never sees a half-written file.

Without a valid snapshot, only disabled/failed-source health is reported; zero-loss counters are not invented.

The output includes:

- `e88_amaneq_heartbeat_{observed,duplicates,missing,late,recovered,discontinuities,invalid_frames}_total`;
- pending-gap and observation-age gauges;
- observer readable/running/age status.

A finished offline scan reports running=0.


## How the counts are made

Frame IDs are 24-bit modulo counters.

Within the default 512-frame reorder window, late arrivals fill pending gaps.
Only gaps older than that window become missing counts.
Duplicate detection is bounded by the same window.
The window is set with `--reorder-window`.

Large forward steps (over 65536) or backward steps beyond the window are discontinuities, not millions of missing frames.
A discontinuity abandons pending gaps separately.

No initial or terminal losses are inferred.

One stored HBF is counted once even if it contains repeated identical delimiters.
Missing or conflicting IDs count as invalid records.


## What the counts do not tell

These are missing records in the observed input, not proof of which board/network/software stage lost data.
