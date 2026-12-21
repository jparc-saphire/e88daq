# Auto sync mode (E16)

This page describes the auto sync mode with E16.

[Back to the README](../README.md)

Set `E16_STATUS_FILE` in the session server configuration to a trusted local
regular file. The input contract is provisional. The producer must atomically
refresh a JSON snapshot such as `{"state":"STOPPED","run":42}` every second,
including while idle. Only STOPPED and RUNNING are accepted. Never refresh
the timestamp of a stale upstream sample. Without this setting sync is unavailable.

The session server owns E16 polling and transition decisions. Select **Auto sync mode
(E16)** under Recording mode or enable it on the controller. Complete initial
device and task initialization manually on an ordinary session. Closing, reloading,
or suspending every tab leaves tracking on. Any controller for the current
session can switch it off. OFF cancels further automatic steps and leaves a
running DAQ running. A command already sent can finish. Restarting the session
server clears automation. Check both DAQs before turning it back on.

Pages read the shared mode and progress from `recording.json`. Manual transitions
while enabled go through the same server worker, target all devices, and use
automatic run-number increment. For individual devices or escape commands,
switch tracking off first. A manual STOP waits for the next E16 run.

The worker connects to the configured local daq-webctl WebSocket, using the
same RUN and STOP hooks as the controller. It checks the launcher inventory
(`timeframe/controller-devices.json`), session ID, device states, run numbers
and fresh E16 samples before automatic transitions. It polls about once a
second. A stable pair of observations is required to join an existing run
or start a new one. E16 STOP or a new run number with a changed start time
ends a tracked E88 run. With no start time the run number identifies a rollover.
An unavailable E16 source pauses decisions. A sent command is never retried
by the worker. Check `sync-transition` entries in `sessions.jsonl` and device
states for acknowledgements. A transition exceeding three minutes disarms
tracking. The two automation checkboxes default to off. **Auto reconfig
(AMANEQ)** follows the Auto sync switch when selected for this session.

Deploy the launcher, server, library and controller together while idle.
For the optional loopback test set `E88_WEBCTL_TEST_PREFIX` to the development
NestDAQ prefix and run `python3 -m unittest discover -s tests -p test_server_sync.py`.
It uses its own Redis, test device states and daq-webctl without hardware hooks.

## Reading the E16 state from Redis

For direct Redis reads, unset `E16_STATUS_FILE` and set `E16_SOURCE=redis`.
Supply `E16_METRICS_HOST`, `E16_METRICS_PORT`, `E16_METRICS_DB` and
`E16_RUN_HOST`, `E16_RUN_PORT`, `E16_RUN_DB` independently. Use only
approved read-only endpoints supporting plain RESP and SELECT without
authentication. Never put credentials in these fields.

The default freshness check reads the `TrgBuilder-0` field of
`metrics:last-update-ns` as Unix nanoseconds. A custom `E16_HEARTBEAT_HASH`
with a different name must use Unix seconds. Verify the producer, clock
alignment and update cadence before enabling sync. The reader rejects future
timestamps and samples older than three seconds. This timestamp tracks
process metrics. State changes are written separately and may lag.
It reads the same device's `metrics:state-id` and `metrics:start_time`
before and after GET of `run_info:latest_run_number`. Only READY (11)
and RUNNING (12) are mapped to STOPPED and RUNNING. Both run number
and start time must change on entry to RUNNING. Other states or inconsistent
reads suspend tracking until a valid pair is confirmed. Verify the actual ordering before using automatic control.

If socket metrics stop in READY, the sender can opt into
`E16_READY_CLOCK=observation` after verifying the state mapping.
Only for READY (11) with a valid, nonfuture `metrics:last-update-ns`
from the current epoch (at least 10^18 ns), this sets `updated_ns` to
the time immediately before the first successful Redis read. Both samples
must agree on state and start time and the read must finish within three
seconds. This proves only that Redis returned READY. A retained READY
value can outlive its producer. Verify publisher liveness independently
before arming. RUNNING requires fresh process metrics. Test with
`python3 e16_status.py --stream --once` on the sender before forwarding.

For RUNNING, the default `E16_RUNNING_CLOCK=heartbeat` checks the metrics
heartbeat. If its clock has a persistent offset, the producer can opt into
`E16_RUNNING_CLOCK=timeseries` after verifying that the state series uses
Redis insertion time, that Redis and the producer clocks agree and that
the producer uses the device's local time zone. For cron, set this option
in the `redis` object of the private sender configuration. This mode reads
`TS.GET ts:TrgBuilder-0:state-id` between the two state reads. It requires
a matching RUNNING point after the run start second and at most three
seconds old. The sender forwards that point's millisecond timestamp in
nanoseconds. An unavailable, inconsistent, future or expired point yields
no sample. The original heartbeat must still be present, well formed and
nonfuture. Redis timestamps indicate ingestion time. Verify that metrics
are delivered promptly and never replayed before enabling tracking.
