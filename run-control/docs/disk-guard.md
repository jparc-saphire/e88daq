# Disk guard

This page describes `disk-guard.py`, which shows which processes use the data disk while a run is written.
Use it to find what slows down the writing of a run.

[Back to the run-control README](../README.md) · If a word is new to you, look it up in the [glossary](../../docs/glossary.md).


## Why it exists

On hard disks, a process that reads while a run is written cuts the write speed to a fraction.

`disk-guard.py` runs on the host that holds the data disk.
While a run is being taken, it reports the processes of its user that have files open there, with how much they read and write.

It only reports: no process is signalled.


## Start it

```bash
run-control/disk-guard.py --data-dir <data dir> --watch <mount point of the data disk> \
    --log <state dir>/disk-guard.jsonl --status <state dir>/disk-guard.json
run-control/disk-guard.py --data-dir <data dir> --watch <mount point> --once --assume-active   # who would be reported now
```

The values to replace:

- `<data dir>`: the directory of the run files.
- `<mount point of the data disk>`: the directory where the data disk is mounted.
- `<state dir>`: a directory for the log and the status file.

The first command keeps watching.
The second looks once and shows who would be reported now.


## When a run counts as being taken

A run is being taken:

- while the run mark `.daq-active` is in the data directory (see [the run mark](run-list.md#the-run-mark-daq-active)), or
- while the newest `runNNNNNN.dat` was modified within `--recent` seconds (10): the FileSink may still be writing out after STOP.


## Which files count

`--watch` names every directory on the same disks (repeat it).
Open files under them count.
The default is the data directory.


## What it reports

Events go to stdout, and one JSON object per line to `--log`:

| Event | When | Contents |
|---|---|---|
| `run-start` | A run starts | — |
| `reader` | A process is first seen during the run | The process and its files |
| `readers` | Every `--summary` seconds | Read and write rates |
| `run-end` | The run ends | Every process seen, with the bytes it read and wrote |

The rates come from `/proc/<pid>/io`, cache hits included.

`--status` holds the current state for a status page.


## What it cannot see

- Processes of other users: their `/proc` cannot be read.
- Readers on other hosts through a network file system.

The writing of the run itself arrives at the disk host through the file server.
So it is not a process of the user there, and it is not reported either.
