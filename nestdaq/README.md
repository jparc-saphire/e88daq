# nestdaq

This directory builds NestDAQ, the DAQ framework, and starts the chain of NestDAQ devices that reads the boards and writes the run files.

It also holds the E88-specific devices and the web controller page.

[Back to the e88daq README](../README.md) · If a word is new to you, look it up in the [glossary](../docs/glossary.md).


## Common tasks

Run all commands from the top directory of the repository.

### 1. Build NestDAQ (once per host)

Build NestDAQ, nestdaq-user-impl (the NestDAQ repository with the standard devices) and the E88 devices on a new host.

Start by copying the template of the host settings and checking the host:

```bash
cp config/local.env.example config/local/nestdaq.env   # fill in the paths
set -a; . config/local/nestdaq.env; set +a
nestdaq/scripts/check-prerequisites.sh                  # read-only host survey
```

Then follow the remaining commands in [Build NestDAQ in detail](docs/building.md).

**Expected:** NestDAQ and its devices are installed in the install prefix (`$NESTDDAQ_PREFIX`), and the E88 devices are in `build/devices`.

### 2. Copy a built prefix to another host

Reuse an installation on another host with the same operating system and compiler, instead of building it again.

```bash
nestdaq/scripts/copy-prefix.sh <source-prefix> <new-prefix>     # <new-prefix> must not exist
```

**Expected:** the new prefix holds `SHA256SUMS` and `COPY-MANIFEST.json`.
Then rebuild the devices against the copy, as explained in [Copy a built prefix](docs/copy-prefix.md).

### 3. Build the online analyzer

The online analyzer (the live monitor) is the pinned submodule `../online-analyzer`.
Build it in `build/online-analyzer`, with both executables; `nda-online-monitor` needs FairMQ from the NestDAQ prefix.

```bash
set -a; . config/local/nestdaq.env; set +a
cmake -S online-analyzer -B build/online-analyzer -DNDA_BUILD_DEVICES=ON \
      -DCMAKE_PREFIX_PATH="$NESTDDAQ_PREFIX" -DBOOST_ROOT="$NESTDDAQ_PREFIX"
cmake --build build/online-analyzer -j
E88PARAM_DIR=<e88param> ctest --test-dir build/online-analyzer
```

Replace `<e88param>` with the directory of the E88 parameter files.
The last line runs the tests of the online analyzer.

Select the monitor build between sessions.
File replay on the same storage can compete with recording.

### 4. Start the chain

Normally the run scripts are started by `run-control/daqctl.py`, not by hand.
See [run-control/README.md](../run-control/README.md).

The default chain is started by `scripts/run-timeframe-chain.py`.
Its options are described in [The time-frame chain launcher](docs/run-timeframe-chain.md).


## More details

| Topic | Document |
|---|---|
| Every build command and the patches | [docs/building.md](docs/building.md) |
| Each patch to nestdaq-user-impl | [patches/nestdaq-user-impl/README.md](patches/nestdaq-user-impl/README.md) |
| Copying an install prefix | [docs/copy-prefix.md](docs/copy-prefix.md) |
| The default chain and all its options | [docs/run-timeframe-chain.md](docs/run-timeframe-chain.md) |
| The older one-board chains | [docs/other-run-scripts.md](docs/other-run-scripts.md) |

The page on the default chain covers reading the boards or replaying saved data, choosing the sources, the online filters, the web controller and the run hooks, the live monitor, runs without a file, the trimmed log lines, and Redis.


## What is in this directory

```
nestdaq/
├── scripts/    build scripts and run scripts
├── devices/    E88-specific NestDAQ devices
├── patches/    patches applied to the build copy of nestdaq-user-impl
├── webctl/     the web controller page
├── lib/        Python modules used by the run scripts
├── topology/   device chains for other board setups (empty for now)
└── docs/       the detailed documents listed above
```

The only device so far is `devices/StfPartSender`.
It sends saved STF multipart messages (one message per line, hex parts) for replay tests.
STF means sub time frame; a multipart message is one message made of several parts.


## Not yet available

`topology/` will hold the device chains for other board setups (more HR-TDC boards, online analyzer and filter outputs).
