# Session page

This page describes the session page: the small web page that starts a DAQ session and prepares or reloads the boards.
It also explains what the page answers to the controller page, and how to end a session that is stuck.

[Back to the run-control README](../README.md) · If a word is new to you, look it up in the [glossary](../../docs/glossary.md).


## What the session page does

`session-server.py` serves a small page that starts a `daqctl.py run --webctl` session with an explicit run number.
It also shows the result of the last session.

The page listens on the loopback address only.
It is reached through the password-protected proxy of the experiment portal.

The command it runs is set in `config/local/session.env` (template: `config/session.env.example`).
`run-control/session-server.py` reads that file by default; `--config` names another one and `--listen` the address to serve on.


## Start a session

### Choose the recording mode

Choose the recording mode before starting a session.
End the session before changing the recording mode.

| Mode | How to select it | What is written |
|---|---|---|
| Filter only | Selected by default | Filter output only |
| Full recording | **Filter only** with **Save main file** checked | Main file and filter output |
| No data files | **Do not write data files** | Nothing |

Checking **Save main file** selects full recording with the normal previous filter settings.

Leaving it unchecked in **Filter only** passes `--filter-only-qa` to daqctl.
It requires an existing `--e88-param` index in the session command.
It starts `b2tt-sc-qa` with these settings:

- 10 workers, prescale 100,
- slope 8.0003242, 500 records with the drift fit of the filter,
- a gate of [−1150, −1000] ns,
- decision windows of 10 ns (SC), 16 ns (MRPC) and [−5, 20] ns (warm-up).

This overrides any previous filter selection or windows.
The controller shows the total received by the filter sinks and their activity over the last ten seconds.
The filter can be adjusted between runs, but cannot be turned off in this mode.

**Do not write data files** skips both outputs.

### Check the run number

The run number is given explicitly; the page proposes the latest used run number plus one.

A run counts as used whether or not it saved a data file.
The run files, the run list entries and the post-run records of the session directories are all searched.
A session that was started but never ran uses no number.

The data file is `runXXXXXX.dat` (six digits) in the storage directory, and an existing file is never overwritten.

### What the page checks before it starts

Before starting, it checks that no session or other board-touching process is running and that the run file does not exist.


## Filter settings of a new session

A new session starts the side-output filter with the settings last set from the page in any session.
These are the kind and the prescale factor, read from `run-settings.jsonl` of the session directories.
They are not the values of the session command.

The start form shows them and warns when the filter is off.

The server appends `--initial-filter-settings KIND:N` to the session command, or fills `{filter_settings}` where the template has it.
It does not do so for a session without data files.

The launcher (`nestdaq/scripts/run-timeframe-chain.py`, which starts and stops the devices of the session) writes it to the settings file that the filter device reads at every RUN.
The device itself still starts as `--sc-filter-prescale` or `--prescale-filter` says, and the output file names follow that start.

The session command's values are used instead:

- when settings cannot run in the session (a kind that needs `--e88-param` when none is given, or a malformed record); these are ignored with a warning,
- when nothing was set from the page yet.


## How the page refreshes itself

Every 3 seconds the page reads `page-state.json`: a signature of the session and prepare state, and the run number to propose.
When a session or a prepare starts, becomes ready, or ends, the page is reloaded.

The proposed run number is updated while the operator has not edited the field.
A hand-edited number is never overwritten; a hint shows the latest proposal.

A start that accepted a proposal which is no longer the latest is refused.
So a page left open cannot start a run with a number that was used meanwhile.


## Prepare and reconfigure the boards

When no session is running, the **Prepare boards** button runs `SESSION_PREPARE_COMMAND` (normally `daqctl.py prepare`) with the same checks.
It works in a new `<date>-prepare` directory.
It shows its result and the boards that are not READY (also as `prepare.json`).
No session can start while it runs.
Without `SESSION_PREPARE_COMMAND` the button is not shown.

The **Reconfigure all AMANEQ boards** button is below the session form, because a session does not need it.
It runs `SESSION_RECONFIG_COMMAND` (normally `daqctl.py reconfig`) the same way, in a `<date>-reconfig` directory, after a confirmation dialog.
It shows its result (also as `reconfig.json`).
Without `SESSION_RECONFIG_COMMAND` the button is not shown.

Sessions, Prepare boards and the reconfiguration exclude each other.

What `reconfig` does, and when not to use some of its options: [daqctl.md](daqctl.md#reload-the-amaneq-boards-reconfig).


## What the page answers to the controller page

The controller page of the running session reads these answers from the session server.

`recording.json`:

- whether the session saves data,
- the run file the FileSink writes now, with the bytes it received and the seconds since data last arrived.

These are read from the session's `FileSink.log`.
The run file itself is not looked at while it is written.
On a network file system, a stat of a file being written makes the client write it out, and the FileSink's next write then waits for the server.

`run-settings.json` / `run-settings`: the side-output filter for the next RUN.
Changes are logged in `run-settings.jsonl` of the session directory.

`run-comment.json` / `run-comment`: the run comment, used from the next RUN.

- It is one line of at most 255 bytes.
- The FileSink writes it into the header and trailer of the run file.
- The run hook records it in `hooks.jsonl`.
- Changes are logged in `run-comments.jsonl`.

`run-comments.json` lists every comment set from the page in all session directories.
It is newest first, at most 500, with the session and its run number.
It feeds the **COMMENTS...** window of the controller page, where a comment can be edited and an earlier one picked with **USE**.

Both JSON answers (`run-settings.json` and `run-comment.json`) also give `latest`: the newest entry of these logs over all session directories.
The LATEST buttons of the controller page use it.


## Ending a stuck session

Use STOP and normal END PROCESS when possible.

If a missing or stalled device prevents shutdown:

1. Check **Force** next to **END PROCESS**.
2. Press **FORCE END PROCESS** and confirm.

This interrupts the entire session, including unselected devices, and may leave incomplete files.
The checkbox starts unchecked.
Canceling clears it, and no command is sent on cancellation.

### What happens after a forced end

The controller posts to `session/force-end` through the session proxy.
The server accepts only the current launcher's identifier from `recording.json`.
The launcher checks its own request file in the session's timeframe directory and enters the same cleanup as an interrupted session.

The cleanup:

1. attempts to turn off HBF,
2. sends TERM to its remaining children,
3. uses KILL for each child that does not exit within five seconds.

Cleanup can take longer than five seconds.
Wait for the session page to show that the session has ended.

If the launcher itself is unresponsive, the request cannot complete.
Check the session log.

The session server, launcher and controller must all support this feature.


## Follow E16 automatically

The session page can also let the E88 runs follow the E16 runs, and recover from alarms.
See [auto sync mode (E16)](e16-auto-sync.md) and [alarm recovery](alarm-recovery.md).
