# Optional Discord data-taking notifications

This page describes `run_discord.py`, an optional worker that posts a message to a Discord channel when a run starts and when it stops.
Discord is a chat service; the worker posts through an *incoming webhook*, a secret URL that lets a program post to one channel.

[Back to the run-control README](../README.md) · If a word is new to you, look it up in the [glossary](../../docs/glossary.md).


## What it needs

Use one independent worker per channel.
It watches the same run list every five seconds, even if the Sheets workers are offline.

It needs only Python and PyYAML.
It never opens data files or uses the DAQ network.
No change to the DAQ release is needed for this worker.


## Set it up and preview

1. Create an incoming webhook for the intended channel.
2. On a private terminal, set HOOK to a new file path in a private directory outside Git.
3. Store the webhook URL and preview the messages:

   ```sh
   python3 run-control/run_discord.py --configure "$HOOK"
   python3 run-control/run_discord.py "$RUNLIST" --first "$FIRST" --comments
   ```

   The first command asks for the URL: paste it at the hidden prompt.
   Do not put it in the command line or a unit file.

   The second command only previews messages locally.

`RUNLIST` is the runlist directory.
Choose FIRST as the first authorized run.
Review who can see DAQ comments before including --comments.


## Start posting

```sh
python3 run-control/run_discord.py "$RUNLIST" --first "$FIRST" --comments --webhook "$HOOK" --state "$STATE" --watch --apply
```

`STATE` is the state file of the worker.
Keep the same STATE path on persistent local storage for every restart of a given channel.


## What the messages say

Both events include the filter and unbiased sampling factor recorded at run start.
For example, `b2tt-sc-qa` with prescale 100 is displayed as `B2TT-E16 and SC-OR + unbias 1/100`.

START includes the E88 and E16 run numbers and the start time in JST (Japan Standard Time).

STOP adds the end time, elapsed time, stop reason and total filtered data size in decimal units.

Unknown E16 numbers are marked explicitly.
Comments are limited to one embed field and mentions are disabled.


## How the data size is counted

The worker sums only the run's filter .dat files using the session suffix.
It excludes the main file, marks, timing sidecars and worker summaries.

It reads file metadata only after STOP.
It waits for the worker summaries and a two-second settling period.
A pending size is updated on the same STOP message.
Missing outputs are marked incomplete after five minutes.

The filter-only QA preset expects ten workers.
For older entries without a worker count outside this preset, the highest observed worker index determines the expected set.


## Delivery and restarts

After downtime or for short runs, both events can arrive together.

Discord confirmation is recorded in SQLite after each post.
Rewrites of completed run lists and restarts skip confirmed events.
A lost acknowledgement or a crash between sending and recording can duplicate a post.

The worker observes rate-limit delays and otherwise retries after a minute in run order.
A revoked webhook must be replaced before delivery can resume.

The same worker can also forward the notices of [alarm recovery](alarm-recovery.md).
