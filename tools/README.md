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

See [docs/diagnostics.md](docs/diagnostics.md).

## Localhost tests of the time-frame chain

See [docs/localhost-tests.md](docs/localhost-tests.md).

## Releases

See [docs/releases.md](docs/releases.md).

## Data copy

See [docs/data-sync.md](docs/data-sync.md).
