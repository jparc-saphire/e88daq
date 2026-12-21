# Build the AMANEQ control tools

This page explains how to build the programs that read and write the registers of the AMANEQ boards, and where they are installed.

[Back to the AMANEQ README](../README.md).
For words such as *register*, *HR-TDC* or *mezzanine*, see the [glossary](../../docs/glossary.md).


## Build the tools

`build-control-tools.sh` builds the tools at the commits pinned in `../../manifests/upstream.yaml`.
A pinned commit is the exact version of another repository that this repository has chosen.

```bash
amaneq/build-control-tools.sh <work-dir>
```

`<work-dir>` is a directory outside this repository.
The sources, the builds and the installed tools go there.

The script needs Git, CMake, make and a C++17 compiler.
The first run also needs network access to GitHub, to clone the sources.
The script itself does not talk to any board.


## What it builds

| Source | Tools | Installed in |
|---|---|---|
| [hul-common-lib](https://github.com/spadi-alliance/hul-common-lib) | `read_register`, `write_register`, `set_hbfstate`, ... | `<work-dir>/hul-common-lib/install/bin/` |
| [amaneq-soft](https://github.com/spadi-alliance/amaneq-soft) | Str-HRTDC tools, including `initialize` | `<work-dir>/amaneq-soft/install/StrHRTDC/bin/` |
| `amaneq/monitor/` in this repository | `amq-mzn-scaler`, `amq-board-health` | `<work-dir>/e88daq-monitor/bin/` |

hul-common-lib and amaneq-soft are the control libraries and tools of the SPADI Alliance.

`initialize` does the DDR alignment and the LUT calibration of both mezzanines of an HR-TDC board.
DDR means double data rate, and LUT means look-up table.

`amq-mzn-scaler` is the reader of the [scaler monitor](scaler-monitor.md).
`amq-board-health` is the reader of the [board health monitor](board-health.md).


## Record the checksums

The script prints the SHA-256 checksum of every installed tool.

Builds are host-specific, so record the hashes of the build that is used on the DAQ host.
