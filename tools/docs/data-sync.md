# Data copy

This page describes how the data directories are copied to another place.

[Back to the tools README](../README.md)

- `e88-data-sync` — one-way copy of the data directories (`junkdata`, `eventdata`, ...) to a directory on another host (rsync over ssh) or a local path.
  `--rate low|normal|high|unlimited|N[K|M|G]` sets the total speed (low 10 MB/s, normal 50 MB/s, high 200 MB/s), `--jobs N` runs N rsync processes side by side that share the rate,
  `--source DIR=NAME` copies DIR to `DEST/NAME/`. `--min-age MIN` leaves out files changed in the last MIN minutes (default 15, so a file still being written is not copied), `--dry-run` lists what would be copied, and `--verify`
  compares checksums afterwards. Nothing is deleted at either end, a file that is already there with the same size and time is not sent again, an interrupted copy continues,
  and only one copy runs at a time. The destination and the directories are set on the command line or in `config/local/data-sync.env` (template: `config/data-sync.env.example`).
  Run `tools/e88-data-sync --help` for the options. The destination has to be reachable without a password.
