# Optional Discord data-taking notifications

This page describes the optional Discord notifications.

[Back to the README](../README.md)

Use one independent worker per channel. It watches the same run list every five seconds,
even if the Sheets workers are offline. It needs only Python and PyYAML. It never opens
data files or uses the DAQ network. No change to the DAQ release is needed for this worker.

Create an incoming webhook for the intended channel. On a private terminal, set HOOK
to a new file path in a private directory outside Git. Paste the URL at the hidden prompt.
Do not put it in the command line or a unit file.

```sh
python3 run-control/run_discord.py --configure "$HOOK"
python3 run-control/run_discord.py "$RUNLIST" --first "$FIRST" --comments
```

The second command only previews messages locally. Choose FIRST as the first authorized
run. Review who can see DAQ comments before including --comments. Keep the same STATE
path on persistent local storage for every restart of a given channel.

```sh
python3 run-control/run_discord.py "$RUNLIST" --first "$FIRST" --comments --webhook "$HOOK" --state "$STATE" --watch --apply
```

Both events include the filter and unbiased sampling factor recorded at run start.
For example, `b2tt-sc-qa` with prescale 100 is displayed as `B2TT-E16 and SC-OR + unbias 1/100`.
START includes E88 and E16 run numbers and the start time in JST. STOP adds the end
time, elapsed time, stop reason and total filtered data size in decimal units. The
worker sums only the run's filter .dat files using the session suffix. It excludes
the main file, marks, timing sidecars and worker summaries. It reads file metadata
only after STOP and waits for the worker summaries and a two-second settling period.
A pending size is updated on the same STOP message. Missing outputs are marked
incomplete after five minutes. The filter-only QA preset expects ten workers.
For older entries without a worker count outside this preset, the highest observed
worker index determines the expected set. Unknown E16 numbers are marked explicitly. Comments
are limited to one embed field and mentions are disabled. After downtime or for short
runs both events can arrive together. Discord confirmation is recorded in SQLite after
each post. Rewrites of completed run lists and restarts skip confirmed events.
A lost acknowledgement or a crash between sending and recording can duplicate a post.
The worker observes rate-limit delays and otherwise retries after a minute in run order.
A revoked webhook must be replaced before delivery can resume.
