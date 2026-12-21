# Build the AMANEQ control tools

This page explains how to build the command-line tools that read and write AMANEQ board registers.

[Back to the AMANEQ README](../README.md)

`build-control-tools.sh <work-dir>` builds, at the commits pinned in `../manifests/upstream.yaml`:

- [hul-common-lib](https://github.com/spadi-alliance/hul-common-lib): `read_register`, `write_register`, `set_hbfstate`, ...
  (`<work-dir>/hul-common-lib/install/bin/`)
- [amaneq-soft](https://github.com/spadi-alliance/amaneq-soft): Str-HRTDC tools, including `initialize`
  (DDR alignment and LUT calibration of both mezzanines; `<work-dir>/amaneq-soft/install/StrHRTDC/bin/`)

The script prints the SHA-256 of every installed tool. Builds are host-specific, so record the hashes of the build that is used on the DAQ host.
