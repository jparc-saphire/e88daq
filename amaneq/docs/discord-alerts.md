# Discord alerts

This page explains the two programs that post monitor alarms to Discord channels.

[Back to the AMANEQ README](../README.md)

- `monitor/sem_discord.py` (posting as "AMANEQ SEU monitor") posts the SEM uncorrectable alarm to a Discord channel. It reads only the collector's
  metrics and the DAQ run mark `<data dir>/.daq-active`, and never accesses a board. While an FPGA reports the
  alarm it posts a message, repeated every minute while a run is being taken and every five minutes otherwise
  (`--running-interval`, `--stopped-interval`); a newly raised FPGA is posted at once, and one message reports the
  clear only when every alarmed FPGA reads 0 in a fresh sample (`--max-age`, 300 s by default); an FPGA the
  collector did not report, or reported from an older sample, is kept as raised, and FPGAs that recover while
  others stay raised are named in that final message. The receiver and the primary are named with their kind, for
  example `receiver/base (B2TT Receiver)`. Mentions are disabled. The webhook file is the one
  written by `../run-control/run_discord.py --configure`. Without `--apply` the messages are only printed:

  ```sh
  python3 amaneq/monitor/sem_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --once
  python3 amaneq/monitor/sem_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --webhook <file> --apply --test-post
  python3 amaneq/monitor/sem_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --webhook <file> --apply
  ```
  With `--apply`, the optional `--alarm-dir` publishes new uncorrectable alarms
  for [automatic recovery](../run-control/README.md#alarm-recovery). This can
  trigger board reconfiguration in opted-in sessions. The DAQ status worker
  forwards job start and completion notices to the run channel. The SEM
  worker continues to report FPGA alarms and clears to its own channel.
  Test posts and dry runs leave the queue untouched.
  `--ignore-fpga <fpga>` (repeatable, for example `--ignore-fpga up --ignore-fpga low`) leaves the FPGAs with
  that `fpga` label out of both the posts and the recovery alarms. A base reconfiguration does not reload the
  HR-TDC mezzanines, so it cannot clear their alarm. The collector and the dashboard still show them.
- `monitor/scaler_discord.py` (posting as "AMANEQ scaler monitor") posts jumps of the scaler rate per detector
  plane to a Discord channel. It reads only the collector's metrics and the run mark, sums the rates of the mapped
  channels of each plane (`e88_amaneq_channel_info{mapped="1"}`) and keeps one-minute means. The typical value of a
  plane is the median of its one-minute means taken during runs over the last 24 hours, kept in a state file across
  restarts (an hour of runs is needed before it is used). A plane is reported when, for two minutes in a row, its
  mean is above 1 kHz and either more than three times the typical value or more than twice the mean of the
  previous ten minutes while that mean was at least half the typical value (a plane coming back with the beam is
  not a jump). Alarms are posted only during a run or within an hour after one; planes starting in the same minute
  share a message, and one message reports a plane back after ten quiet minutes. All factors are options.

  ```sh
  python3 amaneq/monitor/scaler_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --state <file>
  python3 amaneq/monitor/scaler_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --state <file> --webhook <file> --apply
  ```
