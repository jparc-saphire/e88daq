# Alarm recovery

This page describes the automatic alarm recovery of the session server.
When an alarm arrives during a run that follows E16, the server ends the session, reloads all AMANEQ boards, and starts a new session by itself.

[Back to the run-control README](../README.md) · If a word is new to you, look it up in the [glossary](../../docs/glossary.md).

It works only together with the [auto sync mode (E16)](e16-auto-sync.md).
It is selected on the session page with **Auto reconfig (AMANEQ)**, which follows the Auto sync switch.


## Before you select it

Configure the standard **Reconfigure all AMANEQ boards** command and at least one alarm source before selecting this option.
The command is `SESSION_RECONFIG_COMMAND`; see the [session page](session-page.md#prepare-and-reconfigure-the-boards).

There are two kinds of alarm source:

- the built-in B2TT stall detection, which reads the live monitor,
- alarm files written by the SEM monitor or by an external detector.

SEM (soft error mitigation) is the part of the FPGA that finds and corrects radiation-induced errors in its configuration.


## Alarm source 1: the built-in B2TT stall detection

Set `SESSION_ANALYZER_URL` to the live Online Analyzer ROOT HTTP base URL.
The session server samples it in the background every five seconds during tracked runs.

Sampling requires:

- E16 RUNNING,
- a fresh E88 RUNNING summary with all devices selected,
- a matching successful post-run hook.

Leaving RUNNING discards the observation interval and any outstanding result.
No separate process or Discord connection is required.

### What counts as a stall

A stall means that processed frames in `Summary/analyzer_frames` keep increasing while `DAQ/B2TT/record_types` entries stay flat for 30 seconds.
The time is set by `SESSION_B2TT_STALL_SECONDS` (minimum 15).
This is a possible SEU (single event upset: a bit flipped by radiation).

Normal periods without B2TT records can also meet this condition.
Choose an interval longer than normal quiet periods.

A reset, failed read or frozen frame count interrupts the interval.
A new run starts a new observation.

Use the live stream for this DAQ only.
Histogram counters cannot identify the run on their own.
Check the B2TT status in the controller.


## Alarm source 2: alarm files

For SEM or external alarm files, set `SESSION_ALARM_DIR`.

Use a dedicated private directory owned by the session account (mode 0700).
Share it with trusted publishers running with the same UID and synchronized clocks.
These publishers can cause real board writes.
Check their inputs before enabling recovery.

Keep the session server reachable through the same proxy while webctl is down.

The publishers:

- **SEM monitor.** Add `--alarm-dir "$SESSION_ALARM_DIR"` to the live SEM Discord monitor with `--apply`.
  Fresh uncorrectable edges qualify independently of delivery.
  (The SEM Discord monitor is described in [the Discord alerts page of amaneq](../../amaneq/docs/discord-alerts.md).)

- **Run notifications.** Add `--alarm-dir "$SESSION_ALARM_DIR"` to the live `run_discord.py` command with `--apply`.
  It forwards automatic job launch and confirmed board READY to the **same webhook as RUN START and STOP** (see [Discord notifications](discord.md)).
  Keep the existing state file.
  Upgrade the SEM worker first so only one worker consumes notices.
  The SEM worker retains its own alarm and clear messages.
  Notices include the original E88 run, trigger and start time.
  READY describes the board job only.
  Manual jobs are silent.
  Failed deliveries remain queued for retry.
  A lost webhook response can cause a duplicate.

- **External B2TT stall detector.** Only if the built-in monitor is disabled.
  Call this once per new stall, using its original timestamp in seconds:

  ```bash
  python3 nestdaq/lib/auto_reconfig.py "$SESSION_ALARM_DIR" --observed "$ALARM_UNIX_SECONDS"
  ```

  Never forward reminders, test posts, or clears.
  Alternatively run the same script with `--monitor "$LIVE_MONITOR_URL" --stall-seconds "$STALL_SECONDS"` in place of `--observed`.
  Choose at least 15 seconds.
  This detector samples every five seconds and requires advancing analyzer frames with unchanged B2TT record entries in the same generation.
  A frozen monitor alone cannot trigger it.


## What happens during a recovery

Only fresh events (at most 30 seconds old) during a tracked run after arming qualify.

1. The server requests STOP, RESET TASK, RESET DEVICE and END in order.
   It authorizes END only at IDLE, then waits for process exit.
2. Recovery requires clean hooks, file drain and session report, HBF off, and a successful reconfiguration with all boards READY.
3. It starts a new session with the next local run number and the same recording mode.
4. The server checks that the replacement session has the original service names and device counts.
   It initializes the devices and tasks, and follows E16 without a browser.

Open tabs reload for display only.
E16 STOPPED leaves E88 READY.
No forced termination is used.

### The run comment of the new session

Only on automatic recovery, the launcher (`nestdaq/scripts/run-timeframe-chain.py`, which starts and stops the devices of the session) restores the same saved comment as **LATEST**.
It verifies it in the new Redis before devices start.

- A saved empty comment stays empty.
- No history leaves the new session unchanged.
- The automatic copy adds no history entry.
- Unsaved edits are excluded.


## When recovery stops and needs you

Any of these requires manual inspection:

- a failed check,
- a stop exceeding three minutes,
- a reconfiguration exceeding ten minutes,
- another alarm within ten minutes of launching the automatic board job.

Cancelling before the job is launched does not start this cooldown.

Check both DAQs and the session report before taking over.
A repeated alarm can leave E88 running.

Restarting the session server discards an in-progress recovery.


## Follow a recovery

Check the session page and the `auto-reconfig-phase` entries in `sessions.jsonl`.
They show the waiting step, run, trigger, END authorization and age of the last server poll.
A long gap after END is expected.
