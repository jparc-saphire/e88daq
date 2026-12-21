# Missing and duplicated heartbeat-frame records

This page explains how to count missing and duplicated heartbeat-frame records in a recorded file.

[Back to the AMANEQ README](../README.md)

The UDP scaler snapshot contains the instantaneous heartbeat count/frame number, not dedicated lost/duplicate
HBF counters. It cannot establish which HBFs the DAQ received between snapshots. A separate data-side observer
uses the pinned online analyzer's `core/format`; the decoding is not reimplemented here.

```sh
cmake -S amaneq/monitor -B <build-directory>
cmake --build <build-directory>
python3 amaneq/monitor/heartbeat_monitor.py --reader <build-directory>/amq-heartbeat-ids \
  --input <explicit-unfiltered-filesink-file> --unfiltered-input --output <heartbeat-diagnostics.json>
```

Add `--follow` to watch the same growing file after coordinating its disk/CPU load with the DAQ operator.
The observer never discovers files automatically or connects to a live DAQ socket. Start a new observer for each
run/file; no continuity is inferred across runs. Do not use prescaled or filtered inputs: deliberate removal would
look like missing HBFs. A fully absent FEM also needs observation-age monitoring; no terminal-loss estimate is made.

Set `heartbeat_diagnostics` in the scaler collector configuration to the atomic JSON snapshot path. Without a valid
snapshot, only disabled/failed-source health is reported; zero-loss counters are not invented. The output includes
`e88_amaneq_heartbeat_{observed,duplicates,missing,late,recovered,discontinuities,invalid_frames}_total`, pending-gap
and observation-age gauges, and observer readable/running/age status. A finished offline scan reports running=0.

Frame IDs are 24-bit modulo counters. Within the default 512-frame reorder window, late arrivals fill pending gaps;
only gaps older than that window become missing counts. Duplicate detection is bounded by the same window. Large
forward steps (over 65536) or backward steps beyond the window are discontinuities, not millions of missing frames.
A discontinuity abandons pending gaps separately. No initial or terminal losses are inferred. One stored HBF is
counted once even if it contains repeated identical delimiters; missing or conflicting IDs count as invalid records.
These are missing records in the observed input, not proof of which board/network/software stage lost data.
