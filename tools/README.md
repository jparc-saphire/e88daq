# tools

This directory holds tools that are used around the DAQ but are not part of the chain that takes data.

They check recorded files, look for the cause of data loss in the network or on the disk, test the chain on one computer, make releases, and copy data.
None of them writes to a board.

[Back to the README](../README.md) · New words: [glossary](../docs/glossary.md)

## What the labels mean

Each tool below carries one of four labels.

| Label | What the tool does to your system |
|---|---|
| Read only | reads files or counters; prints the result or writes a report file that you name |
| New files | also writes new data files into a new directory that you name; changes nothing else |
| Local test | starts its own chain on the local host; writes its run files to `/dev/shm` (a directory kept in memory) and deletes them afterwards |
| Changes things | writes to the data storage, installs a release on the DAQ host, or copies data to another place |

Read the details page of a tool marked "Changes things" before you use it.

In the commands, a word in angle brackets, such as `<file>`, is a value that you replace.

## Common tasks

### Check a recorded run file

1. Choose one run file (`.dat`) written by the DAQ, and count its time frames:

   ```bash
   python3 tools/compare_recorded_tf.py <file> > check.json
   ```

2. Read the main numbers as shown in step 5 of the [quick start](../docs/quick-start.md#5-check-the-time-frames-in-a-file).

### Make a release

1. Commit and push all changes, so that the working tree is clean and `HEAD` is on `origin/main`.
2. Run the checks with the new tag name:

   ```bash
   tools/prerelease.sh vX.Y.Z
   ```

3. If the last line starts with `ready:`, make and push the tag with the command that it prints.
   If it says `NOT READY`, fix the checks marked `FAIL` and run it again.
4. On the DAQ host, put the release in place with `e88-release`, installed as `/opt/e88daq/bin/e88-release` (this changes things):

   ```bash
   e88-release deploy vX.Y.Z
   ```

Replace `vX.Y.Z` with the new version, for example `v1.2.0`. Details: [docs/releases.md](docs/releases.md).

### Copy data to another place

1. Copy `config/data-sync.env.example` to `config/local/data-sync.env` and fill in the destination and the directories.
2. See what would be copied, without copying:

   ```bash
   tools/e88-data-sync --dry-run
   ```

3. Copy, and compare the checksums afterwards (this changes things at the destination):

   ```bash
   tools/e88-data-sync --verify
   ```

Details: [docs/data-sync.md](docs/data-sync.md).

## Check recorded data

These tools read the files that the DAQ wrote; they need no board. Details: [docs/recorded-data.md](docs/recorded-data.md).

| Tool | Label | Question it answers |
|---|---|---|
| `compare_recorded_tf.py` | Read only | Does every time frame in a file hold data from every board? |
| `decode_amq_strtdc.py` | Read only | How many words of each kind did each channel of an AMANEQ board send? |
| `compare_hbframes.py` | Read only | Did two boards deliver the same heartbeat frames? |
| `demux_timeframe.py` | New files | Is every time frame of a TimeFrameBuilder output complete? |

## Diagnose the network and the write path

These tools look for the cause of data loss on the DAQ hosts. Details: [docs/diagnostics.md](docs/diagnostics.md).

| Tool | Label | Question it answers |
|---|---|---|
| `rx-loss-snapshot.sh` | Read only | Did the receive interface drop packets? |
| `tcp-peer-sample.py` | Read only | Did a board lose data on its way to the DAQ host? |
| `write_path_sampler.py` | Read only | Is the file server or the writing host slowing down the writes? |
| `filesink_stall_vs_dirty.py` | Read only | Did the FileSink stop taking data when the writing host had much unwritten data in memory? |
| `nfs_write_probe.py` | Changes things | How long does each write to the data storage take? |
| `run_guarded.sh` | runs your command | How can I run a long job on a DAQ host without disturbing a run? |

## Localhost tests of the time-frame chain

These tools test the time-frame chain on one computer with recorded data (a *replay*), with no board. Details: [docs/localhost-tests.md](docs/localhost-tests.md).

| Tool | Label | Question it answers |
|---|---|---|
| `replay_timeframe_inputs.py` | New files | Which sub time frames should the replay send? |
| `verify_timeframe_replay.py` | Read only | Did the chain pass every sub time frame through unchanged? |
| `tfb_metric_dup_test.py` | Local test | Does a TimeFrameBuilder survive a rejected metric write? |
| `tfb_stream_test.py` | Local test | Does a TimeFrameBuilder recover after a stall? |
| `run_boundary_test.py` | Local test | Do time frames stay in the file of their own run across STOP and RUN? |

## Releases

A *release* is a version of this repository marked with a Git tag such as `v1.1.26`. Details: [docs/releases.md](docs/releases.md).

| Tool | Label | Question it answers |
|---|---|---|
| `prerelease.sh` | Read only | Is this commit ready to be tagged? |
| `e88-release` | Changes things (except `status`) | Which release runs, and how do I switch to another one? |

## Data copy

Details: [docs/data-sync.md](docs/data-sync.md).

| Tool | Label | Question it answers |
|---|---|---|
| `e88-data-sync` | Changes things at the destination | How do I copy the data directories to another host or disk? |
