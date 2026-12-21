# Publishing the E16 status

This page describes how to bring the E16 run state from the E16 Redis to the E88 session server, for the [auto sync mode (E16)](e16-auto-sync.md).
A small program, `e16_status.py`, runs on the E16 side (the *producer*) and writes a status file that the session server reads.

[Back to the run-control README](../README.md) · If a word is new to you, look it up in the [glossary](../../docs/glossary.md).


## Choose a way

| Way | Use it when |
|---|---|
| [Over an existing NFS share](#publish-status-over-an-existing-nfs-share) | Both sides already share a network file system |
| [Over SSH](#stream-status-over-ssh-without-a-shared-filesystem) | There is no shared file system |
| [Over SSH, kept running by cron](#keep-the-ssh-sender-running-with-user-cron) | The SSH stream must restart by itself |

NFS (Network File System) lets several hosts use the same directory.
SSH is the secure remote login, used here to carry the status.
cron runs commands at fixed times for a user.

All three use the six Redis connection variables described in [Read the E16 state directly from Redis](e16-auto-sync.md#read-the-e16-state-directly-from-redis).


## Publish status over an existing NFS share

Run the publisher on the Redis side with Linux and Python 3.8 or later.

1. Copy only `nestdaq/lib/e16_status.py` and `nestdaq/lib/redis_lite.py` into the same private directory.
2. Export the six Redis connection variables.
3. Use a dedicated NFS directory with one trusted writer.
4. Test a single update, then run the foreground loop:

   ```bash
   python3 e16_status.py --once "$STATUS_DIR"
   python3 e16_status.py "$STATUS_DIR"
   ```

`STATUS_DIR` is the NFS directory.
The publisher checks the working directory mount before contacting Redis.

Each successful sample replaces `status.json` atomically with mode 0644.
On failure the old file ages out.

On the receiving server, use a local path.
Set `E16_SOURCE=export` and set `E16_STATUS_FILE` to the full snapshot path.
This mode checks both file age and the upstream timestamp and retains the run start value.

Restrict write access to the trusted producer, since file changes can drive run transitions.
Keep clocks synchronized and verify actual observations before enabling tracking.

A blocked NFS write can stall the publisher.
Stop the publisher before unmounting.


## Stream status over SSH without a shared filesystem

### Prepare the key and the receiver

Use a dedicated key approved for status transfer.
Keep the private key on the producer.

Install the two Python files listed above (`e16_status.py` and `redis_lite.py`) in a trusted directory on each host.

On the receiver, use the session server account and a separate local directory owned by that account with mode 0700.
The receiver writes only status.json (0600) and a lock in that directory.

Use a verified client address and absolute paths in the receiving account's authorized_keys entry.
Replace the placeholders before installation.

```text
restrict,from="<producer-address>",command="/usr/bin/python3 /absolute/code/e16_status.py --receive /absolute/private/status" ssh-ed25519 <public-key>
```

This key can supply run transitions; protect it accordingly.
Verify the host key independently.

### Send the status

Export the six Redis settings on the producer.
Run the following in Bash with the destination and key variables set (`STATUS_DEST` and `STATUS_KEY`).

```bash
set -o pipefail
python3 e16_status.py --stream --once |
  ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes \
    -o ControlPath=none -o ClearAllForwardings=yes -i "$STATUS_KEY" "$STATUS_DEST" e16-status
```

Test with tracking off.
Verify the file, timestamp units, clock alignment and run ordering.

For continuous operation omit --once.
One SSH session carries the stream.

Configure the session server with E16_SOURCE=export and E16_STATUS_FILE pointing to the received status.json.
Never run both publishers against the same file.

### What the sender does when a sample is bad

During continuous transmission the sender waits for a new sample, and emits no data during that gap, if:

- the heartbeat is stale or in the future,
- the state or start time changes during the read,
- a running device lacks a start time,
- the timestamp regresses.

A single read still fails immediately.

When the state ID is missing, malformed or outside 11 and 12, the continuous sender keeps the SSH stream open.
It retries at the normal one-second cadence.
It sends no substitute state or run number.
The last snapshot still expires.

Once the state is recognized, missing or malformed run numbers and heartbeats remain errors.

### What the receiver does

The receiver drops expired or future frames and waits for a fresh one.
It reports the signed age on stderr.
EOF after a dropped frame returns an error.

Malformed input, a sender error or a lost connection still requires a manual restart.

The private cache uses atomic replacement without per-frame fsync.
Check controller state manually after a gap.
A checked controller rechecks both runs when delivery resumes.

A disconnected receiver leaves the last file to expire.
A blocked connection can hold the writer lock until it closes.


## Keep the SSH sender running with user cron

### Prepare the sender

Put `cron_sender.py`, `e16_status.py` and `redis_lite.py` from `nestdaq/lib` in a private directory on the authorized producer.
Use Linux, Python 3.8 or later, user cron and a noninteractive SSH key.

Verify the host key and manual transfer first.
Stop any manually started stream.

Place a private `sender.json` next to the scripts with the following fields:

- `host` is the short local host name and `uid` is the numeric sender UID.
- `destination` is the SSH account and host in user@host form.
  The key path is `~/.ssh/e16-status`.
  No password prompts or SSH agent are required if the dedicated key is usable without an agent.
- `redis` maps the six Redis environment variables to strings.
  Include optional timing settings only after checking the source.

### Install, check and remove

Run `python3 cron_sender.py install` as the producer user.
The installer adds one marked entry, preserving unrelated entries.
Avoid concurrent crontab edits.

Use `python3 cron_sender.py status` to inspect the lock, cron entry and log location.
Verify arrival separately on the receiver.

Run `python3 cron_sender.py remove` to remove the marked entry and signal the managed stream to stop.
Keep the directory in place until it stops.

### How it keeps the stream alive

Each minute a tick attempts a nonblocking exclusive flock in a private host-local directory under /tmp.
One supervisor holds the lock for the full stream lifetime.
If either side exits, the supervisor stops the other side.
The next minute retries.

Missing samples may still disarm automatic tracking.
A locked supervisor does not prove fresh data.

The manager never starts the controller or enables automatic tracking.
