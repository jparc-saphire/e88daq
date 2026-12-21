# Alarm recovery

This page describes the automatic alarm recovery.

[Back to the README](../README.md)

Configure the standard **Reconfigure all AMANEQ boards** command and at
least one alarm source before selecting this option.

Set `SESSION_ANALYZER_URL` to the live Online Analyzer ROOT HTTP base URL.
The session server samples it in the background every five seconds during
tracked runs. Sampling requires E16 RUNNING, a fresh E88 RUNNING summary
with all devices selected and a matching successful post-run hook. Leaving
RUNNING discards the observation interval and any outstanding result.
No separate process or Discord connection is required. A stall
means that processed frames in `Summary/analyzer_frames` keep increasing
while `DAQ/B2TT/record_types` entries stay flat for 30 seconds
(`SESSION_B2TT_STALL_SECONDS`, minimum 15). This is a possible SEU.
Normal periods without B2TT records can also meet this condition. Choose an
interval longer than normal quiet periods. A reset, failed read or frozen
frame count interrupts the interval. A new run starts a new observation.
Use the live stream for this DAQ only. Histogram counters cannot identify
the run on their own. Check the B2TT status in the controller.

For SEM or external alarm files set `SESSION_ALARM_DIR`. Use a dedicated private
directory owned by the session account (mode 0700), shared with trusted
publishers running with the same UID and synchronized clocks. These publishers
can cause real board writes. Check their inputs before enabling recovery.
Keep the session server reachable through the same proxy while webctl is down.

* Add `--alarm-dir "$SESSION_ALARM_DIR"` to the live SEM Discord monitor
  with `--apply`. Fresh uncorrectable edges qualify independently of delivery.
* Add `--alarm-dir "$SESSION_ALARM_DIR"` to the live `run_discord.py`
  command with `--apply` to forward automatic job launch and confirmed board
  READY to the **same webhook as RUN START and STOP**. Keep the existing
  state file. Upgrade the SEM worker first so only one worker consumes
  notices. The SEM worker retains its own alarm and clear messages.
  Notices include the original E88 run, trigger and start time. READY
  describes the board job only. Manual jobs are silent. Failed deliveries
  remain queued for retry. A lost webhook response can cause a duplicate.
* Only if the built-in monitor is disabled, from an external B2TT stall detector call
  `python3 nestdaq/lib/auto_reconfig.py "$SESSION_ALARM_DIR" --observed "$ALARM_UNIX_SECONDS"`
  once per new stall using its original timestamp in seconds. Never forward
  reminders, test posts, or clears. Alternatively run the same script with
  `--monitor "$LIVE_MONITOR_URL" --stall-seconds "$STALL_SECONDS"` in place of
  `--observed`. Choose at least 15 seconds. This detector samples every five
  seconds and requires advancing analyzer frames with unchanged B2TT record
  entries in the same generation. A frozen monitor alone cannot trigger it.

Only fresh events (at most 30 seconds old) during a tracked run after arming
qualify. The server requests STOP, RESET TASK, RESET DEVICE and END in order,
authorizes END only at IDLE, then waits for process exit. Recovery requires clean
hooks, file drain and session report,
HBF off, and a successful reconfiguration with all boards READY. It starts a
new session with the next local run number and the same recording mode.
Only on automatic recovery, the launcher restores the same saved comment
as **LATEST** and verifies it in the new Redis before devices start. A saved
empty comment stays empty. No history leaves the new session unchanged.
The automatic copy adds no history entry. Unsaved edits are excluded.
The server checks that the replacement session has the original service names
and device counts, initializes the devices and tasks, and follows E16 without
a browser. Open tabs reload for display only. E16 STOPPED leaves E88 READY.
No forced termination is used. A failed check, a stop exceeding three minutes,
a reconfiguration exceeding ten minutes or another alarm within ten minutes
of launching the automatic board job requires manual inspection. Cancelling
before the job is launched does not start this cooldown. Check both DAQs and the session
report before taking over. A repeated alarm can leave E88 running.
Check the session page and the `auto-reconfig-phase` entries in
`sessions.jsonl` for the waiting step, run, trigger, END authorization and
age of the last server poll. A long gap after END is expected.
Restarting the session server discards an in-progress recovery.
