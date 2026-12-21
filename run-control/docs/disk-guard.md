# Disk guard

This page describes `disk-guard.py`.

[Back to the README](../README.md)

On hard disks a process that reads while a run is written cuts the write speed to a fraction. `disk-guard.py` runs on the host
that holds the data disk and reports, while a run is being taken, the processes of its user that have files open there, with how
much they read and write. It only reports: no process is signalled.

```bash
run-control/disk-guard.py --data-dir <data dir> --watch <mount point of the data disk> \
    --log <state dir>/disk-guard.jsonl --status <state dir>/disk-guard.json
run-control/disk-guard.py --data-dir <data dir> --watch <mount point> --once --assume-active   # who would be reported now
```

- A run is being taken while the run mark `.daq-active` is in the data directory (see Run list entries), or while the newest
  `runNNNNNN.dat` was modified within `--recent` seconds (10): the FileSink may still be writing out after STOP.
- `--watch` names every directory on the same disks (repeat it); open files under them count. The default is the data directory.
- Events (stdout, and one JSON object per line in `--log`): `run-start`, `reader` (a process first seen during the run, with its
  files), `readers` (every `--summary` seconds: read and write rates from `/proc/<pid>/io`, cache hits included) and `run-end`
  (every process seen, with the bytes it read and wrote). `--status` holds the current state for a status page.
- Not seen: processes of other users (their `/proc` cannot be read) and readers on other hosts through a network file system;
  the writing of the run itself arrives there through the file server and is not a process of the user.
