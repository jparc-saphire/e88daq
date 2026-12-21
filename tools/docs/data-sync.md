# Data copy

This page describes how the data directories are copied to another place with `tools/e88-data-sync`.

[Back to the tools README](../README.md)

If a word on this page is new to you, look it up in the [glossary](../../docs/glossary.md).


## What it does

`e88-data-sync` makes a one-way copy of the data directories (`junkdata`, `eventdata`, ...).
The destination is a directory on another host, reached with rsync over ssh, or a local path.

rsync is a program that copies only the files that are missing or changed at the destination.

It is careful in these ways:

- Nothing is deleted at either end.
- A file that is already there with the same size and time is not sent again.
- An interrupted copy continues.
- Only one copy runs at a time.


## Before you start

The destination has to be reachable without a password.

Set the destination and the directories on the command line, or in `config/local/data-sync.env`.
The template of that file is `config/data-sync.env.example`.

Run `tools/e88-data-sync --help` for the options.


## Copy the data

1. See what would be copied, without copying anything:

   ```bash
   tools/e88-data-sync --dry-run
   ```

2. Copy, and compare the checksums afterwards:

   ```bash
   tools/e88-data-sync --verify
   ```


## Options

| Option | What it does | Default |
|---|---|---|
| `--dest DEST` | where to copy to | from the settings file |
| `--rate low\|normal\|high\|unlimited\|N[K\|M\|G]` | total speed | `normal` |
| `--jobs N` | runs N rsync processes side by side; they share the rate | 1 |
| `--source DIR=NAME` | copies DIR to `DEST/NAME/` | |
| `--min-age MIN` | leaves out files changed in the last MIN minutes | 15 |
| `--dry-run` | lists what would be copied | |
| `--verify` | compares checksums afterwards | |

The named rates are low 10 MB/s, normal 50 MB/s, and high 200 MB/s.

The default of `--min-age` is 15 minutes, so a file still being written is not copied.
