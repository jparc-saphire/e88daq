# The time-frame chain launcher

This page describes `nestdaq/scripts/run-timeframe-chain.py`, the script that starts the default DAQ chain, and all its options.

Normally the script is started by `run-control/daqctl.py`, not by hand (see [run-control/README.md](../../run-control/README.md)).

[Back to the nestdaq README](../README.md)

If a word is new to you, look it up in the [glossary](../../docs/glossary.md).
In this page, paths such as `scripts/` and `webctl/` are relative to the `nestdaq/` directory.


## What the chain does

The chain has one `AmQStrTdcSampler` → `STFBuilder` pair per entry of `data_sources` in the setup file.
For example, the trigger receiver and several HR-TDC boards each get one pair.

All pairs send to one `TimeFrameBuilder`, which sends to one `FileSink`:

```
AmQStrTdcSampler → STFBuilder ─┐
AmQStrTdcSampler → STFBuilder ─┼→ TimeFrameBuilder → FileSink → runXXXXXX.dat
AmQStrTdcSampler → STFBuilder ─┘
```

Each sub time frame (STF) holds one heartbeat frame.
So the TimeFrameBuilder joins the sources by heartbeat-frame number.

The output is `runXXXXXX.dat` in the storage directory, where `XXXXXX` is the run number with six digits.


## Options at a glance

| Option | Section |
|---|---|
| `--live`, `--set-hbfstate`, `--allow-untagged`, `--preflight`, `--hul-state` | [Read the boards](#read-the-boards) |
| `--replay`, `--sender` | [Replay saved sub time frames](#replay-saved-sub-time-frames) |
| `--sources` | [Choose the data sources](#choose-the-data-sources) |
| `--tfb-out-buffer` | [Set the output buffer](#set-the-output-buffer) |
| `--sc-filter-prescale`, `--e88-param`, `--sc-filter-exe` | [Run the SC coincidence filter](#run-the-sc-coincidence-filter) |
| `--prescale-filter` | [Run the plain prescale filter](#run-the-plain-prescale-filter) |
| `--initial-filter-settings` | [Change the filter between runs](#change-the-filter-between-runs) |
| `--filter-kind`, `--filter-workers` | [Choose the filter kind and the number of workers](#choose-the-filter-kind-and-the-number-of-workers) |
| `--filter-b2tt-slope` | [Take B2TT timing samples](#take-b2tt-timing-samples) |
| `--filter-without-file` | [Keep the filter without a run file](#keep-the-filter-without-a-run-file) |
| `--webctl` | [Control the session from a web browser](#control-the-session-from-a-web-browser) |
| `--analyzer-http`, `--analyzer-memory-gb` | [Run a local live monitor](#run-a-local-live-monitor) |
| `--dqm-bind` | [Send the monitor stream to another host](#send-the-monitor-stream-to-another-host) |
| `--monitor-prescale` | [Set the monitor sampling](#set-the-monitor-sampling) |
| `--no-file` | [Run without a run file](#run-without-a-run-file) |

`python3 nestdaq/scripts/run-timeframe-chain.py --help` lists every option, including the filter windows that are not described here.


## Read the boards or replay saved data

### Read the boards

`--live` reads the boards listed in the setup file.

`--set-hbfstate` switches the heartbeat state (HBF state) of the MIKUMARI root on for the capture and off afterwards.

`--live` refuses a checkout that is not a clean tag (a release with no local changes).
`--allow-untagged` starts it anyway.

`--preflight` and `--hul-state` hand the board status and the last HUL parameter files to the run list entries.
See [Run list entries](#run-list-entries).

### Replay saved sub time frames

`--replay FILE ... --sender build/devices/StfPartSender` feeds saved STFs instead of boards.
Give one file per selected source.

Prepare the input files with `tools/replay_timeframe_inputs.py`.

### Choose the data sources

`--sources NAME ...` uses only the named `data_sources` entries, in that order.
The default is all entries, in the order of the setup file.

The service names follow the entry names.
For example, `hrtdc2` becomes `Hrtdc2Input` → `Hrtdc2STF`.


## Set the output buffer

`--tfb-out-buffer N` is the number of messages queued on each side between the TimeFrameBuilder and the FileSink.

The default is 10000, about 5 s of time frames.
0 gives the FairMQ default of 1000.

The buffer lets a FileSink wait a few seconds for its disk without stopping the TimeFrameBuilder and the sources.
It costs memory only while the FileSink is behind: about 0.5 MB per time frame at 1 GB/s.


## Run an online filter on the side output

The *side output* of the TimeFrameBuilder, called `dqm` (data-quality monitoring), sends copies of time frames to an online filter.
The filter keeps some of them in a separate file.

The run file is unchanged.
The TimeFrameBuilder sends to the side output only when the filter can take the time frame.

There is one side-output filter per session.

### Run the SC coincidence filter

`--sc-filter-prescale N --e88-param INDEX` also runs the SC coincidence filter on the `dqm` side output.

- `N` is the unbiased prescale factor (N >= 1): the choice of time frames does not depend on their content.
- `INDEX` is the E88 parameter index used by the filter.

The filter is the device `e88-sc-filter-device` of `../online-filter`, built in `build/online-filter`.
`--sc-filter-exe` gives another path to it.

A second FileSink (`FilterSink`) writes the kept time frames next to the run file:

- `runXXXXXX_sc.dat`, the kept time frames.
- `runXXXXXX_sc.marks.tsv`
- `runXXXXXX_sc.summary.json`

The summaries are copied into the chain report.

### Run the plain prescale filter

`--prescale-filter N` runs the plain prescale in the same way.

It keeps 1 of N time frames, does not read their content and needs no parameters.
It writes `runXXXXXX_ps.dat`.

### Change the filter between runs

The kind of the filter and N can be changed between runs.
The kinds are `sc`, `sc-mrpc`, `sc-mrpc-pairs`, `e16-sc`, `b2tt-sc`, `b2tt-sc-qa`, `b2tt-sc-win`, `trigger`, `prescale` and `off`.

The filter reads `run-settings.txt` in the output directory at every RUN.
The file is written at the start of the session and replaced by the session page.

`--initial-filter-settings KIND:N` makes the start value the settings of the previous session, instead of the filter options.

The file names keep the suffix of the session.
The summary of each run records the kind and N used.

### Choose the filter kind and the number of workers

`--filter-kind` sets the kind of the filter at the start.
The kinds are `sc`, `sc-mrpc`, `sc-mrpc-pairs`, `e16-sc`, `b2tt-sc`, `b2tt-sc-qa`, `b2tt-sc-win` and `trigger`.
The output files are named after the kind.

`--filter-workers N` runs N filter devices (*workers*) on the same `dqm` output.
Each worker has its own files (`_w1` ... `_wN`) and its own unbiased prescale: 1 of N of the time frames it receives.
Marks and summaries are written per worker.

One filter of the `sc-mrpc` kinds handles about 0.3 GB/s of time frames.
The TimeFrameBuilder skips the time frames that no filter can take.
So too few workers lose time frames; check for losses under load.

### Take B2TT timing samples

`--filter-kind b2tt-sc-qa --sc-filter-prescale 100` selects about 1% of whole frames, by run and by a hash of the time frame.
It writes one `.marks.tsv.timing.bin` file per worker.

Supply the calibrated slope with `--filter-b2tt-slope` or with the parameter settings.
See [the filter options and timing format](https://github.com/jparc-saphire/nestdaq-filter/blob/7200d4e0514fee9048345c15dfd966461b5f5e8b/docs/b2tt-calibration.md).

`--filter-kind b2tt-sc-win` makes the same selection.
It keeps only the time windows of a coincidence in the frames it keeps ([windows](https://github.com/jparc-saphire/nestdaq-filter/blob/7200d4e0514fee9048345c15dfd966461b5f5e8b/docs/time-window.md)).
The session page can select it between runs.

### Keep the filter without a run file

`--filter-without-file` is used with `--no-file` and a side-output filter.
It keeps the filter instead of skipping it.

The filter's files are then the only output of the run.
The live monitor remains available.


## Control the session from a web browser

`--webctl ADDR:PORT` starts `daq-webctl`, the NestDAQ web controller, at that address and port.
The browser then does the state transitions, RUN, STOP, the run number and END.

Open `http://ADDR:PORT/daq-webctl.html` in the browser.
Replace `ADDR:PORT` with the address and the port given to `--webctl`.

### Reach the page safely

Bind to 127.0.0.1.
Reach the page through an SSH tunnel or through the password-protected proxy of the experiment portal.

### The controller page

The page is `webctl/daq-webctl.html`, given to `daq-webctl` with `--doc-root`.
It is based on the NestDAQ page and keeps its MIT License (`webctl/LICENSE-nestdaq`).

A state transition button can be pressed only when every chosen device is in the state the transition starts from.

- No button can be pressed during a transition, or for up to 5 s after a press until the states change.

- Only RESET DEVICE and END PROCESS can be pressed, with a confirmation, when the devices disagree, when one is in ERROR, or when a transition has not moved for 30 s.

- No button can be pressed when the page has lost the controller.

The page colours the cell of the current state of each service.

The page also does three things through the session page (`../run-control/session-server.py`), under the same proxy:

- It shows whether the session saves data: the newest run file and its size, or "NOT SAVING DATA" for a `--no-file` session.

- It sets the side-output filter for the next RUN.
  APPLY LATEST applies the filter settings applied most recently from the page, also from an earlier session.

- It sets the run comment.
  LATEST fills in the comment set most recently, also from an earlier session; press SET to use it.

These three show "unknown" when the session page cannot be reached.

After END PROCESS, once the session has ended, the page goes to the session page (`session/`) to start the next one.

### What happens around RUN and STOP

`scripts/webctl-hook.py` runs around RUN and STOP.

After RUN, it waits until every sampler has connected and then switches the HBF state of the root on.

Before STOP, it switches the HBF state off and holds STOP until the data path is empty:

- at least 1 s longer than the buffer timeout of the TimeFrameBuilder, so that its last incomplete time frames are sent;
- and until every FileSink has logged two once-a-second rate lines with nothing received;
- at most 60 s. After that, STOP is published anyway and the hook record has a warning.

This matters because the devices stay up between the runs of a session.
A time frame still queued at STOP would otherwise be written at the start of the next run's file.

The FileSinks receive one time frame as one multipart message (`--multipart true`).
So a STOP never splits a time frame between two files.
At STOP the FileSinks write what is still queued to the run's file before the trailer (`patches/nestdaq-user-impl/0002-filesink-stop-drain.patch`).

The session ends when every device has exited (END), or on Ctrl-C or SIGTERM (the termination signal of a process).
The HBF state is switched off then as well.

The hook results are in `hooks.jsonl` in the output directory.
The post-run record also holds the run number and the run comment.

### Run list entries

The same hooks create and complete the run list entry of every run.
The entry is `<data-dir>/runlist/runNNNNNN.yaml`, with a snapshot of the configuration (see [run-control/README.md](../../run-control/README.md)).

The hooks make the entry from `session-context.json`, which the chain writes in the output directory at its start.

A failure to record is listed in the hook record and never stops the run.

### The run comment

The run comment is the Redis key `run_info:run_comment` of the session.
At RUN, the FileSink writes it into the header and the trailer of the run file (at most 255 bytes).

`daq-webctl` itself cannot set the comment.
So the controller page sets it through the session page.

When the session server restarts a session after automatic reconfiguration, the launcher restores the latest saved comment in the Redis of the new session before starting the devices.

### When daq-webctl restarts

`daq-webctl` aborts when a browser drops its WebSocket (the live connection of the page) abruptly.

It keeps no state of its own, so the launcher restarts it.
The restarts are recorded as `webctl_restarts` in `report.json`.
The devices and the run continue.


## Watch the data live

Live monitoring works with or without a run file, including filter-only runs.

Rebuild the TimeFrameBuilder with patch 0003 (`patches/nestdaq-user-impl/0003-live-monitor.patch`) before using either option below.
Choose one of the two outputs.

### Run a local live monitor

`--analyzer-http ADDR:PORT` starts `nda-online-monitor` (the live monitor program) locally, with the initial run number of the session.

It serves JSROOT (the web viewer of ROOT histograms) while the devices are RUNNING.

The launcher limits its address space to 64 GiB by default and disables core dumps.
`--analyzer-memory-gb` sets the limit; 0 disables it.

### Send the monitor stream to another host

`--dqm-bind IPV4:PORT` starts a FairMQ proxy (log: `DqmRelay.log`).
It forwards the dedicated monitor IPC socket (a local, inter-process connection) to TCP.

Use a private network interface.
Any host that can reach it can receive the stream.

Connect one remote `nda-online-monitor` with:

```
--control static --channel-config name=in,type=pull,method=connect,address=tcp://IPV4:PORT,rcvBufSize=4
```

Replace `IPV4:PORT` with the IPv4 address and the port given to `--dqm-bind`.

### Set the monitor sampling

`--monitor-prescale N` offers the first built frame and every Nth frame after it to the monitor.
The default is 32.

Each copy gets one send with zero timeout, with short queues.
The TimeFrameBuilder reports skipped sends at STOP.

Sampling and drops produce gaps and can bias rates and timing distributions.
Check continuity on the recorded data.

### What the monitor does not read

The filter keeps its own `dqm` socket.

Neither monitoring option reads the run file.
Disable independent file followers separately to avoid replay I/O.
Use `nda-replay` explicitly for file analysis.


## Run without a run file

`--no-file` starts no FileSink, so no run file is written.
The TimeFrameBuilder runs with `--discard-output true` and discards the time frames.

The TimeFrameBuilder writes an error line for every discarded time frame (about 0.1 kB each, some 0.7 GB per hour).
The launcher leaves these lines out of `TimeFrameBuilder.log`.
It counts them, writes one summary line per minute, and records the total in `log_lines_left_out` of `report.json`.

Side-output filters are skipped, unless explicitly retained (see [Keep the filter without a run file](#keep-the-filter-without-a-run-file)).
A skipped filter is recorded as `side_filter_skipped`.


## Lines left out of the log

In every run, the launcher leaves the TimeFrameBuilder's debug lines for incomplete time frames out of `TimeFrameBuilder.log`.
These lines are `#D Output incomplete TF` and `#D TFB Fail.`.

The launcher counts them and writes one summary line per minute.

Sources that lose heartbeat frames made these lines 5 GB in eight hours.
The number of incomplete time frames stays in the online analyzer.


## Redis

Every invocation starts its own Redis on 127.0.0.1.
It has the RedisTimeSeries module, which the TimeFrameBuilder needs for its metrics.

The launcher stops only the processes it started.
