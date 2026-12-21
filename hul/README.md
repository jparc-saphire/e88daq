# hul

Configuration and tools for the HUL boards.

- `trigger/` — trigger parameters for E88 and tools to write and read back the registers ([trigger/README.md](trigger/README.md)).
  The control software is [jparc-saphire/hul-trigger](https://github.com/jparc-saphire/hul-trigger), a submodule at a pinned commit (`trigger/hul-trigger`).
- `mtx/` — matrix trigger parameters for E88 and the control programs that write them ([mtx/README.md](mtx/README.md)).
  The control software is [jparc-saphire/hul-mtx3d](https://github.com/jparc-saphire/hul-mtx3d), a submodule at a pinned commit (`mtx/hul-mtx3d`).

FPGA firmware sources are not kept here. Every write is recorded with the SHA-256 of the parameter file by `trigger/trgctl.py`.

The run list entry of every run records the HUL trigger firmware and the last parameter files written.
The matrix trigger settings are not recorded with each run yet.


