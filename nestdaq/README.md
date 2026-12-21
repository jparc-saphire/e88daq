# nestdaq

NestDAQ build scripts, run scripts, and E88-specific devices.

## Build NestDAQ (once per host)

See [docs/building.md](docs/building.md).

## Copy a built prefix to another host

See [docs/copy-prefix.md](docs/copy-prefix.md).

## Run scripts

Normally these are started by `run-control/daqctl.py`, not by hand.

- The time-frame chain launcher `scripts/run-timeframe-chain.py`: [docs/run-timeframe-chain.md](docs/run-timeframe-chain.md).
- Other run scripts: [docs/other-run-scripts.md](docs/other-run-scripts.md).

## Online analyzer

The online analyzer is the pinned submodule `../online-analyzer`. Build it in `build/online-analyzer` (both executables;
`nda-online-monitor` needs FairMQ from the NestDAQ prefix):

```bash
set -a; . config/local/nestdaq.env; set +a
cmake -S online-analyzer -B build/online-analyzer -DNDA_BUILD_DEVICES=ON \
      -DCMAKE_PREFIX_PATH="$NESTDDAQ_PREFIX" -DBOOST_ROOT="$NESTDDAQ_PREFIX"
cmake --build build/online-analyzer -j
E88PARAM_DIR=<e88param> ctest --test-dir build/online-analyzer
```

Select the monitor build between sessions. File replay on the same storage can compete with recording.

## Devices

- `devices/StfPartSender` — sends saved STF multipart messages (one message per line, hex parts) for replay tests.

## Topology

`topology/` will hold the device chains for other board setups (more HR-TDC boards, online analyzer and filter outputs).
