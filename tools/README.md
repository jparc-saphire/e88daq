# tools

Offline checks of captured data, read-only diagnostics of the network and the write path, localhost tests of the
time-frame chain, and release and data-copy tools. None of them writes to a board.

- `decode_amq_strtdc.py` — counts AMANEQ StrTdc words (data, heartbeat delimiters, trailers, throttling) per channel
  in a raw SiTCP capture or a FileSink file.
- `compare_hbframes.py` — compares the heartbeat-frame numbers of two captures (missing, duplicated, offset).
- `demux_timeframe.py` — checks a TimeFrameBuilder output (each TF has every FEM of the setup once, matching IDs, no duplicates,
  FileSink trailer) and writes the unchanged STF stream of each source to `<role>.stf`.
- `replay_timeframe_inputs.py` — extracts STF messages from saved per-board files as replay input for `nestdaq/scripts/run-timeframe-chain.py --replay`.
- `verify_timeframe_replay.py` — checks a replay output against those inputs byte by byte.
- `compare_recorded_tf.py` — reads the TF/STF headers of FileSink files and counts the coverage per source and per FEM, the HR-TDC
  heartbeat delimiters, and with `--b2tt` the Receiver B2TT records per second.

## Network and write-path diagnostics (read only)

Run them on the DAQ hosts during or around a run. They read counters and logs and do not change any setting.

- `rx-loss-snapshot.sh <interface> [seconds] [interval_ms]` — the loss-related counters of a receive interface (link, ring, `ethtool -S`,
  softnet, `nstat`, socket buffer sysctls) and the peak receive rate at a short interval. Take it before and after a run and compare.
- `tcp-peer-sample.py <peer-prefix> [seconds] [interval_ms] [out.csv]` — per board connection (`ss -tin`): receive rate, receive queue,
  out-of-order and duplicate-ACK counters, RTT. Board-side loss shows up as out-of-order packets and a rate that stalls and catches up.
- `write_path_sampler.py --side server|client` — one JSON line per second: on the NFS server the ZFS transaction groups and write throttle
  of `--pool`, the nfsd counters and disk totals; on the writing host the dirty/writeback memory and the WRITE/COMMIT counters of the mount
  holding `--dir`. `--until-inactive FILE` stops 30 s after the run mark has gone. It never opens the run file being written.
- `filesink_stall_vs_dirty.py` — per session, the seconds in which the FileSink took in nothing (from its per-second log, read over ssh)
  against the dirty memory of the writing host from Prometheus (`--prometheus-url`, `--instance`).
- `nfs_write_probe.py` — writes a test file to the data storage (zeros, random bytes or bytes of a run file, optionally paced) and records
  the time of every `write()` and the NFS client counters. Use it only while no DAQ session is running. `--txg POOL` samples the ZFS
  transaction groups on the server side instead.
- `run_guarded.sh DATA_DIR LOG -- command ...` — runs a command (for example an offline analysis on a DAQ host) only while no run is
  being taken, and kills it if the run mark `DATA_DIR/.daq-active` appears (exit status 99).

## Localhost tests of the time-frame chain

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

## Releases

- `prerelease.sh vX.Y.Z` — checks before a tag is made: the tag name is free, the tree is clean and pushed, the submodules are at the recorded
  commits, shell scripts parse, the Python tests pass. Nothing is changed.
- `e88-release status|deploy <tag>|rollback` — on the DAQ host, puts a tagged release in place (clone, build, check, read-only, switch
  `current`, restart the session page) and goes back to the previous one. It refuses to run while a DAQ session or any DAQ process is running, removes a
  half-built release on failure, and logs every call. Install it as `/opt/e88daq/bin/e88-release`. The session page service (run by the DAQ user, `Restart=on-failure`) is restarted by killing its
  main process, so no root and no sudoers entry are needed; `restart-session` does only the restart. `sync` copies the records kept on the DAQ host (`state/`, `config/`) to a shared directory, one way,
  without deleting anything and without files above 200 MB; `deploy` and `stop-session` call it at the end. The records are written on the local disk on purpose, so that a stalled shared disk cannot stop the DAQ. See the header of the script for the environment variables.

## Data copy

- `e88-data-sync` — one-way copy of the data directories (`junkdata`, `eventdata`, ...) to a directory on another host (rsync over ssh) or a local path.
  `--rate low|normal|high|unlimited|N[K|M|G]` sets the total speed (low 10 MB/s, normal 50 MB/s, high 200 MB/s), `--jobs N` runs N rsync processes side by side that share the rate,
  `--source DIR=NAME` copies DIR to `DEST/NAME/`. `--min-age MIN` leaves out files changed in the last MIN minutes (default 15, so a file still being written is not copied), `--dry-run` lists what would be copied, and `--verify`
  compares checksums afterwards. Nothing is deleted at either end, a file that is already there with the same size and time is not sent again, an interrupted copy continues,
  and only one copy runs at a time. The destination and the directories are set on the command line or in `config/local/data-sync.env` (template: `config/data-sync.env.example`).
  Run `tools/e88-data-sync --help` for the options. The destination has to be reachable without a password.
