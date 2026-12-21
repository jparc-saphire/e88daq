# Run list

This page describes the run list entries and the run list index.

[Back to the README](../README.md)

## Run list entries

Every RUN of a session creates `<data-dir>/runlist/runNNNNNN.yaml`, and every STOP completes it. The fields follow the run list
template of the analysis side (`schema_version` 1: `run`, `beamtime`, `trigger`, `daq`, `file`, `quality`, `record`). A value that is
not known is the string `UNBOUND`, never empty and never a guess; what the shift writes (run type, beam time kind, quality) stays
`UNBOUND` here. An entry is written to a temporary file and renamed, and an existing entry is never overwritten.

- `record.status` is `PARTIAL` from RUN until the run ends and `COMPLETE` after. `run.stop_reason` is `normal` for a STOP,
  `manual` when the session was stopped by a signal during a run, and `error` when it failed; the entries still `PARTIAL` when the
  session ends are completed that way. `record.missing_required` lists the required fields that are still `UNBOUND`.
- `release` is the tag and commit of this repository, the commits of the submodules, and whether the run was allowed from an
  untagged or modified checkout. `daq.software` holds the SHA-256 of the NestDAQ programs and the prefix copy manifest.
- `snapshot` lists the configuration actually used, copied into `runNNNNNN.snapshot/` with the SHA-256 of every file: the setup file,
  the E88 parameter index and the files it selects for the run number (`--e88-param`), the filter settings, the HUL trigger
  parameter files named by `--hul-state`, a dump of the session Redis (the topology, `run_info`, and the parameters), and the board
  status read before the session (`--preflight`, written by `daqctl.py run`).
- `daq.samplers` has one row per data source: the address, the femId, the role and TDC type, the firmware identity read from the board, and
  whether its links were ready. `trigger.hul_trigger.firmware` is the HUL firmware version (`--hul-trgctl`, a read only access), and its
  parameter files are named from the last `trgctl.py write` (`--hul-state`; writes made by hand with the upstream programs are not seen).
- `file` names the run file. The FileSink writes the trailer and closes the file a moment after STOP, so the size and the SHA-256 are
  filled in later by a detached process that waits until no process has the file open for writing (the entry shows
  `sha256_state: pending` until then). It reads the whole file again at the lowest CPU and disk priority and gives way to the DAQ:
  it pauses while a run is being taken and resumes after, so with runs back to back the hash advances between runs.
- A run is marked in the data directory by `.daq-active` (JSON: token, session, host, time). The RUN hook writes it before the data
  flow starts (sessions that write run files only); it is removed when the FileSink has closed the run file (by the hasher of that
  run), when a run ends without a run file, and when the session ends. A mark older than 24 hours is ignored as left over by a
  crash. The hasher checks it every 32 MiB, and also pauses while a run file of another run is open for writing (the hashers of
  other runs, which only read their files, do not count). Other programs that read the
  data disk can look at the same mark to stay off the disk during a run. If that process is lost, `python3 nestdaq/lib/runrecord.py hash <entry>` does it by hand.
- A failure to record never stops a run: it is listed in `record.problems`, and in the hook record of `hooks.jsonl`.
- Not recorded yet: the mezzanine settings of the HR-TDC boards (bypass, ToT filter), slow control, the scan of the
  run file (`file_scan`), and the shift's selections before a run (the run cannot be refused for missing ones yet).

## Run list index

`python3 run-control/runlist-index.py DATA_DIR [--readme] [--force]` reads the run list entries under `DATA_DIR/runlist/` and writes
`runlist/index.md` and `runlist/index.tsv`: one row per run with its type, trigger, boards, file, size and state. With `--readme` it also
writes a `README.md` in `DATA_DIR` that explains the layout. Existing files are not replaced without `--force`. The index is not
updated automatically; run it after a run or a session to refresh it.

The script also checks the entries against the files and lists the problems at the end of the index: a run file that is missing, a size
that differs from the entry, an entry saying there is no file while a file exists, a file without an entry, an entry that cannot be
read, and runs that have other records (`runNNNNNN.*.yaml`) of the same run number.
