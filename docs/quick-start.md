# Quick start

This page takes you from a fresh copy of the repository to your first look at recorded E88 data.

You will not touch any board or any running DAQ.
Everything here works on your own computer or on an analysis server.

[Back to the README](../README.md)


## Before you start

You need:

- A Linux shell, and basic use of `git`.
- Python 3.8 or newer with the PyYAML package.
- About 30 minutes.

For steps 3 to 5 you also need one recorded run file and its run list entry.
Data files are not in this repository; ask the DAQ team where the data of the experiment are kept.
A small file is enough, for example a filter output file (`runNNNNNN_ps.dat` or `runNNNNNN_<kind>-w1.dat`).

If a word is new to you, look it up in the [glossary](glossary.md).
For the big picture, read [how the DAQ works](how-it-works.md) first or alongside.


## 1. Get the code

This fetches the repository and the public submodules used in this walkthrough.

```bash
git clone https://github.com/jparc-saphire/e88daq.git
cd e88daq
git submodule update --init --recursive online-analyzer hul/trigger/hul-trigger hul/mtx/hul-mtx3d
```

**Expected:** a new directory `e88daq` with `README.md`, `nestdaq/`, `run-control/` and the other directories.

**If it fails:** if the submodule directories (for example `online-analyzer/`) are empty, repeat the last command inside `e88daq`.

To build filters as well, use an account with SSH read access to [nestdaq-filter](https://github.com/jparc-saphire/nestdaq-filter) and run `git submodule update --init online-filter`. A full recursive clone also needs that access. See the [filter build guide](https://github.com/jparc-saphire/nestdaq-filter/blob/7200d4e0514fee9048345c15dfd966461b5f5e8b/docs/online-operation.md).


## 2. Run the unit tests

The unit tests check the DAQ software with simulated boards.
They need no board and no NestDAQ installation.

```bash
python3 -m unittest discover -s tests
```

**Expected:** after about one minute the last lines are similar to

```
Ran 446 tests in 55.288s

OK (skipped=23)
```

The numbers change between versions.
`skipped` tests need programs that are not installed on your computer; that is normal.

**If it fails:**

- `ModuleNotFoundError: No module named 'yaml'`: install PyYAML with `python3 -m pip install --user pyyaml` and run the tests again.
- Any `FAIL` or `ERROR`: note the name of the test and report it to the DAQ team.


## 3. Find a run and its run list entry

Every run has a run list entry: a YAML file in the `runlist/` directory next to the data files.
It records when the run was taken, with which release, and with which board and trigger settings.

Set two shell variables to the data directory and the run number you want to look at.
Replace `<data-directory>` with the directory you were given, and `<run-number>` with a run number such as `300`.

```bash
DATA=<data-directory>
RUN=$(printf 'run%06d' <run-number>)
ls "$DATA" | grep "^$RUN"
```

**Expected:** the files of that run, for example

```
run000300_b2tt-sc-qa-w1.dat
run000300_b2tt-sc-qa-w1.marks.tsv
run000300_b2tt-sc-qa-w1.summary.json
...
```

The names are explained in [how the DAQ works](how-it-works.md#6-what-a-run-leaves-behind).

**If it fails:** if nothing is listed, check the run number. Some runs wrote no file (for example monitoring runs without data files).


## 4. Read the run list entry

```bash
less "$DATA/runlist/$RUN.yaml"
```

**Expected:** a YAML file that starts like this:

```yaml
schema_version: 1
run_id: run-2026nov-000300
run:
  run_number: 300
  daq_controller_run_id: UNBOUND
  start_time: '2026-12-15T13:36:56+09:00'
  stop_time: '2026-12-15T13:49:40+09:00'
  stop_reason: normal
  operator: UNBOUND
```

Look for these parts:

- `run`: start, stop and duration of the run.
- `release`: the tag of this repository that took the run.
- `daq.samplers`: the data sources and the state of each board.
- `trigger`: the trigger settings.

A value of `UNBOUND` means it was not recorded.

Press `q` to leave `less`.


## 5. Check the time frames in a file

`tools/compare_recorded_tf.py` reads the headers of every time frame in a file and counts them.
It does not change the file.

Choose one `.dat` file of the run from step 3:

```bash
FILE=$DATA/${RUN}_b2tt-sc-qa-w1.dat
python3 tools/compare_recorded_tf.py "$FILE" > check.json
```

It reads the whole file. A file of 8 GB takes about ten seconds on a fast disk, and longer over a network.

The result in `check.json` is long. Print the main numbers:

```bash
python3 -c '
import json
d = json.load(open("check.json"))
for key in ("run", "tf_count", "ids_with_all_fems", "mismatched_stf_ids", "duplicate_id_entries"):
    print(f"{key:22s} {d[key]}")
'
```

**Expected:** for a file without problems,

```
run                    300
tf_count               41168
ids_with_all_fems      41168
mismatched_stf_ids     0
duplicate_id_entries   0
```

What the numbers mean:

- `tf_count`: the number of time frames in the file.
- `ids_with_all_fems`: the number of time frames that contain data from every data source.
  If it is smaller than `tf_count`, some time frames miss a board. `stf_counts` in `check.json` shows how many sub time frames each board sent.
- `mismatched_stf_ids`: sub time frames whose heartbeat-frame number differs from that of their time frame. It should be 0.
- `duplicate_id_entries`: time frames that appear twice. It should be 0.

**If it fails:**

- `No such file or directory`: check `FILE`, `DATA` and `RUN` with `echo "$FILE"`.
- A Python error that mentions a format: the file may be cut off, for example because it was still being written. Try another run.


## Next steps

- Learn how the data are produced: [how the DAQ works](how-it-works.md).

- Look at the other offline checks (words per channel, heartbeat frames, B2TT records): [tools/README.md](../tools/README.md).

- Build NestDAQ and the E88 devices: [nestdaq/README.md](../nestdaq/README.md).
  After that you can run the whole chain on your own computer with recorded data, without boards:
  see [localhost tests of the time-frame chain](../tools/README.md#localhost-tests-of-the-time-frame-chain).

- Take real runs, only with the DAQ team: [run-control/README.md](../run-control/README.md).
