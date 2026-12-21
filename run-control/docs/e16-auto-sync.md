# Auto sync mode (E16)

This page describes the auto sync mode, in which the session server starts and stops the E88 runs when the E16 runs start and stop.
It also describes how the session server reads the E16 state, from a status file or directly from the E16 Redis.

[Back to the run-control README](../README.md) · If a word is new to you, look it up in the [glossary](../../docs/glossary.md).


## Give the session server the E16 state

Set `E16_STATUS_FILE` in the session server configuration to a trusted local regular file.
Without this setting sync is unavailable.

The input contract is provisional.
The producer must atomically refresh a JSON snapshot such as `{"state":"STOPPED","run":42}` every second, including while idle.
Only STOPPED and RUNNING are accepted.
Never refresh the timestamp of a stale upstream sample.

How to produce this file on the E16 side: [publishing the E16 status](e16-status-publishing.md).
To read the E16 Redis directly instead, see [Read the E16 state directly from Redis](#read-the-e16-state-directly-from-redis).


## Turn it on and off

The session server owns E16 polling and transition decisions.

1. Select **Auto sync mode (E16)** under Recording mode, or enable it on the controller.
2. Complete the initial device and task initialization manually on an ordinary session.

Closing, reloading, or suspending every tab leaves tracking on.

Any controller for the current session can switch it off.
OFF cancels further automatic steps and leaves a running DAQ running.
A command already sent can finish.

Restarting the session server clears automation.
Check both DAQs before turning it back on.

The two automation checkboxes default to off.
**Auto reconfig (AMANEQ)** follows the Auto sync switch when selected for this session; see [alarm recovery](alarm-recovery.md).


## Manual commands while it is on

Pages read the shared mode and progress from `recording.json`.

Manual transitions while enabled go through the same server worker, target all devices, and use automatic run-number increment.
For individual devices or escape commands, switch tracking off first.
A manual STOP waits for the next E16 run.


## How the worker decides

The worker connects to the configured local daq-webctl WebSocket, using the same RUN and STOP hooks as the controller.
(daq-webctl is the program behind the controller page; a WebSocket is a lasting connection between a web page and a server.)

Before automatic transitions it checks:

- the launcher inventory (`timeframe/controller-devices.json`),
- the session ID,
- the device states,
- the run numbers,
- fresh E16 samples.

The launcher is `nestdaq/scripts/run-timeframe-chain.py`, which starts and stops the devices of the session.

It polls about once a second.

- A stable pair of observations is required to join an existing run or start a new one.
- E16 STOP, or a new run number with a changed start time, ends a tracked E88 run.
  With no start time, the run number identifies a rollover.
- An unavailable E16 source pauses decisions.

A sent command is never retried by the worker.
Check `sync-transition` entries in `sessions.jsonl` and device states for acknowledgements.
A transition exceeding three minutes disarms tracking.


## Deploy and test

Deploy the launcher, server, library and controller together while idle.

For the optional loopback test, set `E88_WEBCTL_TEST_PREFIX` to the development NestDAQ prefix and run:

```bash
python3 -m unittest discover -s tests -p test_server_sync.py
```

It uses its own Redis, test device states and daq-webctl without hardware hooks.


## Read the E16 state directly from Redis

For direct Redis reads, unset `E16_STATUS_FILE` and set `E16_SOURCE=redis`.

Supply these six settings independently:

- `E16_METRICS_HOST`, `E16_METRICS_PORT`, `E16_METRICS_DB`,
- `E16_RUN_HOST`, `E16_RUN_PORT`, `E16_RUN_DB`.

Use only approved read-only endpoints supporting plain RESP and SELECT without authentication.
(RESP is the protocol that Redis clients speak; SELECT chooses a Redis database by number.)
Never put credentials in these fields.

### Freshness check

The default freshness check reads the `TrgBuilder-0` field of `metrics:last-update-ns` as Unix nanoseconds.
A custom `E16_HEARTBEAT_HASH` with a different name must use Unix seconds.

Verify the producer, clock alignment and update cadence before enabling sync.
The reader rejects future timestamps and samples older than three seconds.

This timestamp tracks process metrics.
State changes are written separately and may lag.

### How the state is read

It reads the same device's `metrics:state-id` and `metrics:start_time` before and after GET of `run_info:latest_run_number`.

- Only READY (11) and RUNNING (12) are mapped to STOPPED and RUNNING.
- Both run number and start time must change on entry to RUNNING.
- Other states or inconsistent reads suspend tracking until a valid pair is confirmed.

Verify the actual ordering before using automatic control.

### When metrics stop in READY: E16_READY_CLOCK

If socket metrics stop in READY, the sender can opt into `E16_READY_CLOCK=observation` after verifying the state mapping.

This applies only for READY (11) with a valid, nonfuture `metrics:last-update-ns` from the current epoch (at least 10^18 ns).
It sets `updated_ns` to the time immediately before the first successful Redis read.
Both samples must agree on state and start time, and the read must finish within three seconds.

This proves only that Redis returned READY.
A retained READY value can outlive its producer.
Verify publisher liveness independently before arming.
RUNNING requires fresh process metrics.

Test with `python3 e16_status.py --stream --once` on the sender before forwarding.

### When the heartbeat clock is offset: E16_RUNNING_CLOCK

For RUNNING, the default `E16_RUNNING_CLOCK=heartbeat` checks the metrics heartbeat.

If its clock has a persistent offset, the producer can opt into `E16_RUNNING_CLOCK=timeseries`.
First verify that:

- the state series uses Redis insertion time,
- Redis and the producer clocks agree,
- the producer uses the device's local time zone.

For cron, set this option in the `redis` object of the private sender configuration (see [publishing the E16 status](e16-status-publishing.md#keep-the-ssh-sender-running-with-user-cron)).

This mode reads `TS.GET ts:TrgBuilder-0:state-id` between the two state reads.
It requires a matching RUNNING point after the run start second and at most three seconds old.
The sender forwards that point's millisecond timestamp in nanoseconds.

An unavailable, inconsistent, future or expired point yields no sample.
The original heartbeat must still be present, well formed and nonfuture.

Redis timestamps indicate ingestion time.
Verify that metrics are delivered promptly and never replayed before enabling tracking.
