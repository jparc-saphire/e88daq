# Discord alerts

This page explains the two programs that post monitor alarms to Discord channels: one for SEM alarms and one for jumps of the scaler rates.
Discord is a chat service; a program posts to one of its channels through a *webhook*, a private web address of that channel.

[Back to the AMANEQ README](../README.md).
For words such as *FPGA*, *run* or *trigger receiver*, see the [glossary](../../docs/glossary.md).


## What both programs have in common

Both programs read only the metrics of the [scaler monitor](scaler-monitor.md) collector and the DAQ run mark `<data dir>/.daq-active`.
The run mark is a file that exists in the data directory while a run is being taken.
Neither program accesses a board.

Without `--apply` the messages are only printed.

The webhook file is the one written by `run-control/run_discord.py --configure` (see [run-control/README.md](../../run-control/README.md)).

In the commands below:

- `<listen>` is the address at which the collector serves its metrics (`listen` in its settings).
- `<data dir>` is the DAQ data directory.
- `<file>` after `--webhook` is the webhook file; after `--state`, a file of your choice.


## Post SEM alarms

`monitor/sem_discord.py` (posting as "AMANEQ SEU monitor") posts the SEM uncorrectable alarm to a Discord channel.
SEM and SEU are explained in [SEM monitor](sem-monitor.md).

```sh
python3 amaneq/monitor/sem_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --once
python3 amaneq/monitor/sem_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --webhook <file> --apply --test-post
python3 amaneq/monitor/sem_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --webhook <file> --apply
```

The first line checks once and only prints.
The second line posts one test message.
The third line runs and posts.

### When it posts

While an FPGA reports the alarm, it posts a message.
The message is repeated every minute while a run is being taken and every five minutes otherwise (`--running-interval`, `--stopped-interval`).
A newly raised FPGA is posted at once.

One message reports the clear, only when every alarmed FPGA reads 0 in a fresh sample (`--max-age`, 300 s by default).
An FPGA the collector did not report, or reported from an older sample, is kept as raised.
FPGAs that recover while others stay raised are named in that final message.

The receiver and the primary are named with their kind, for example `receiver/base (B2TT Receiver)`.
Mentions are disabled.

### Automatic recovery

With `--apply`, the optional `--alarm-dir` publishes new uncorrectable alarms for [automatic recovery](../../run-control/README.md#alarm-recovery).
This can trigger board reconfiguration in opted-in sessions.

The DAQ status worker forwards job start and completion notices to the run channel.
The SEM worker continues to report FPGA alarms and clears to its own channel.

Test posts and dry runs leave the queue untouched.

### Leave out some FPGAs

`--ignore-fpga <fpga>` (repeatable, for example `--ignore-fpga up --ignore-fpga low`) leaves the FPGAs with that `fpga` label out of both the posts and the recovery alarms.

A base reconfiguration does not reload the HR-TDC mezzanines, so it cannot clear their alarm.
The collector and the dashboard still show them.


## Post jumps of the scaler rates

`monitor/scaler_discord.py` (posting as "AMANEQ scaler monitor") posts jumps of the scaler rate per detector plane to a Discord channel.
A detector plane is one detector/module/layer combination; the planes come from the [detector names](detector-names.md) of the channels.

```sh
python3 amaneq/monitor/scaler_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --state <file>
python3 amaneq/monitor/scaler_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --state <file> --webhook <file> --apply
```

The first line only prints; the second line posts.

### How it finds a jump

It sums the rates of the mapped channels of each plane (`e88_amaneq_channel_info{mapped="1"}`) and keeps one-minute means.

The typical value of a plane is the median of its one-minute means taken during runs over the last 24 hours.
It is kept in a state file across restarts.
An hour of runs is needed before it is used.

A plane is reported when, for two minutes in a row, its mean is above 1 kHz and either:

- more than three times the typical value, or
- more than twice the mean of the previous ten minutes, while that mean was at least half the typical value.

The second condition makes sure that a plane coming back with the beam is not a jump.

### When it posts

Alarms are posted only during a run or within an hour after one.
Planes starting in the same minute share a message.
One message reports a plane back after ten quiet minutes.

All factors are options:

| Value | Default | Option |
|---|---|---|
| minutes in a row | 2 | `--persist` |
| lowest rate | 1 kHz | `--floor-hz` |
| factor over the typical value | 3 | `--typical-factor` |
| factor over the previous ten minutes | 2 | `--jump-factor` |
| hours for the typical value | 24 | `--typical-hours` |
| minutes of runs needed | 60 | `--min-typical-minutes` |
| posting time after a run | 3600 s | `--after-run` |
| quiet minutes before "back" | 10 | `--rearm` |
