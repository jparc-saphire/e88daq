# Using the HUL trigger tools

This page lists the files of `hul/trigger/` and explains what `build-tools.sh` and `trgctl.py` do, their options, and when they refuse to run.

[Back to hul/trigger](../README.md)

If a word on this page is new to you, look it up in the [glossary](../../../docs/glossary.md).

*Upstream* means the [jparc-saphire/hul-trigger](https://github.com/jparc-saphire/hul-trigger) repository, kept as the submodule `hul/trigger/hul-trigger`.

## What is in this directory

| Path | What it is |
|---|---|
| `hul-trigger/` | submodule: the upstream sources (`software/`: program sources and reference parameter files) |
| `software/` | the programs built by `build-tools.sh`, and `build-info.json`; ignored by Git |
| `build-tools.sh` | builds the programs from the submodule with the board address from the host settings |
| `trgctl.py` | checks a parameter file, writes it, verifies every read-back value, reads the firmware version |
| `param/` | parameter files (see [parameter-files.md](parameter-files.md)) |

The built programs are `bin/Register`, `bin/NimIO`, `bin/Debug` and `bin/ReconfigFPGA`.
`software/` is ignored by Git because the board address is compiled into the programs.

## What the build does

The upstream programs take the board address from a header file at compile time.

The script copies `software/` of the submodule (Makefile, `src/`, `include/`) to `hul/trigger/software/`.
It generates that header from `HUL_TRIGGER_IP` and builds there, so the submodule stays clean.

It records the commit, the address, and the SHA-256 checksum of every program in `hul/trigger/software/build-info.json`.

It refuses a submodule with local changes, or a submodule at another commit than the pinned one.

## What check does

`check` compares the file with the upstream reference in the submodule (`software/param/example.txt` or `software/nim_param/nimio.txt`).
It reports missing, unknown, and duplicated keys, and values outside the ranges written in the comments of the reference.

The upstream programs stop at the first missing key, after writing the registers before it.
They also ignore unknown keys.
So `write` always runs `check` first and refuses a file with errors.

## What write does

`<new-dir>` is the new directory given with `--out`.

`write` asks for confirmation; `--yes` skips it.

It runs the program in `<new-dir>` and compares every written value with the value read back.
The result is `OK`, `READBACK_MISMATCH`, or `FAILED`.

`<new-dir>` keeps a copy of the parameter file, the read-back log of the program, and `report.json`.
`report.json` holds the build, the address, the SHA-256 of the parameter file, the command, the output, and the written and read-back values.

A failed write may leave the board partially configured.

`RGN3::RST_PSCNT` is a reset pulse that the program writes without reading back.

Nothing is retried. `ReconfigFPGA` is built but not wrapped by `trgctl.py`.

## When the tools refuse to run

The tools refuse to run in these cases:

- `HUL_TRIGGER_IP` differs from the address of the build.
- A program differs from the build record.
- For `write`: the build was made from another commit than the submodule's.

## Options

| Option | Environment variable | What it does |
|---|---|---|
| `--software <dir>` | `HUL_TRIGGER_SOFTWARE` | uses a build in another directory |
| `--state-dir <dir>` | `HUL_TRIGGER_STATE` | after every write, also writes `<dir>/last-register.json` or `last-nimio.json` |

The file from `--state-dir` holds the time, the result, the parameter file and its SHA-256, and where the copy and the report are.
The run list entries of `run-control` read them to name the HUL settings of a run.
Writes made by hand with the upstream programs are not seen.

## Run the programs by hand

The programs in `software/bin/` can also be run by hand, as in the upstream instructions.
Then nothing is checked or recorded.

Run them in a scratch directory.
They write their read-back log (`last.log`, `nimio.log`) to the current directory.
Git ignores these two names under `hul/trigger/`.
