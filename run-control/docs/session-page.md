# Session page

This page describes the session page (`session-server.py`).

[Back to the README](../README.md)

- `session-server.py` serves a small page (loopback only, behind the password-protected proxy of the experiment portal) that
  starts such a `--webctl` session with an explicit run number and shows the result of the last one. Choose the recording mode before starting a session.
  **Filter only** is selected by default. Check **Save main file** beside it to select full recording
  with the normal previous filter settings. Leaving it unchecked in **Filter only** passes `--filter-only-qa`
  to daqctl. It requires an existing `--e88-param` index in the session command and starts `b2tt-sc-qa`
  with 10 workers, prescale 100, slope 8.0003242, 500 records with the drift fit of the filter, a gate of [−1150, −1000] ns and decision windows
  of 10 ns (SC), 16 ns (MRPC) and [−5, 20] ns (warm-up). This overrides any previous filter selection or windows.
  The controller shows the total received by the filter sinks and their activity over the last ten seconds.
  The filter can be adjusted between runs, but cannot be turned off in this mode. **Do not write data files**
  skips both outputs. End the session before changing the recording mode. For the controller page of the running session it also answers `recording.json` (whether the session
  saves data, and the run file the FileSink writes now with the bytes it received and the seconds since data last arrived, read
  from the session's `FileSink.log`; the run file itself is not looked at while it is written, because on a network file system a
  stat of a file being written makes the client write it out and the FileSink's next write then waits for the server), `run-settings.json` / `run-settings` (the side-output filter for the next RUN;
  changes are logged in `run-settings.jsonl` of the session directory), and `run-comment.json` / `run-comment` (the run comment,
  one line of at most 255 bytes, used from the next RUN: the FileSink writes it into the header and trailer of the run file and
  the run hook records it in `hooks.jsonl`; changes are logged in `run-comments.jsonl`). `run-comments.json` lists every comment set from the page in all session directories (newest first, at most 500, with the session and its run number) for the **COMMENTS...** window of the controller page, where a comment can be edited and an earlier one picked with **USE**. Both JSON answers also give `latest`, the
  newest entry of these logs over all session directories, for the LATEST buttons of the controller page. Before starting it checks that no session or other board-touching process is running and that the
  run file does not exist. The command it runs is set in `config/local/session.env` (template: `config/session.env.example`).
  When no session is running, the **Prepare boards** button runs `SESSION_PREPARE_COMMAND` (normally `daqctl.py prepare`) with
  the same checks, in a new `<date>-prepare` directory, and shows its result and the boards that are not READY (also as
  `prepare.json`). No session can start while it runs. Without `SESSION_PREPARE_COMMAND` the button is not shown.
  The **Reconfigure all AMANEQ boards** button, below the session form because a session does not need it, runs `SESSION_RECONFIG_COMMAND` (normally `daqctl.py reconfig`) the same way,
  in a `<date>-reconfig` directory, after a confirmation dialog, and shows its result (also as `reconfig.json`). Sessions,
  Prepare boards and the reconfiguration exclude each other. Without `SESSION_RECONFIG_COMMAND` the button is not shown.
- The session page refreshes itself: every 3 seconds it reads `page-state.json` (a signature of the session and prepare state, and the run
  number to propose). When a session or a prepare starts, becomes ready, or ends, the page is reloaded. The proposed run number is updated
  while the operator has not edited the field; a hand-edited number is never overwritten (a hint shows the latest proposal). A start that
  accepted a proposal which is no longer the latest is refused, so a page left open cannot start a run with a number that was used meanwhile.
- A new session starts the side-output filter with the settings last set from the page in any session (kind and prescale factor,
  from `run-settings.jsonl` of the session directories), not with the values of the session command. The start form shows them
  and warns when the filter is off. The server appends `--initial-filter-settings KIND:N` to the session command (or fills
  `{filter_settings}` where the template has it), except for a session without data files. The launcher writes it to the settings
  file the filter device reads at every RUN; the device itself still starts as `--sc-filter-prescale` or `--prescale-filter` says, and
  the output file names follow that start. Settings the session cannot run (a kind that needs `--e88-param` when none is given, or a
  malformed record) are ignored with a warning, and the session command's values are used. When nothing was set from the page yet,
  the session command's values are used.

## Ending a stuck session

Use STOP and normal END PROCESS when possible. If a missing or stalled device
prevents shutdown, check **Force** next to **END PROCESS**, then press
**FORCE END PROCESS** and confirm. This interrupts the entire session,
including unselected devices, and may leave incomplete files. The checkbox
starts unchecked. Canceling clears it. No command is sent on cancellation.

The controller posts to `session/force-end` through the session proxy.
The server accepts only the current launcher's identifier from `recording.json`.
The launcher checks its own request file in the session's timeframe directory
and enters the same cleanup as an interrupted session. It attempts to turn off
HBF, sends TERM to its remaining children, and uses KILL for each child that
does not exit within five seconds. Cleanup can take longer than five seconds.
Wait for the session page to show that the session has ended. If the launcher
itself is unresponsive, the request cannot complete. Check the session log.
The session server, launcher and controller must all support this feature.
