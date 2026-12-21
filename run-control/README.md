# run-control

This part of e88daq checks the front-end boards, prepares them, and takes runs.

The main program is `daqctl.py`.
Operators usually start it from the *session page*, a small web page served by `session-server.py`.

[Back to the e88daq README](../README.md) · If a word is new to you, look it up in the [glossary](../docs/glossary.md).


## Before you start

The tasks on this page touch the real boards and the running DAQ.
Do them only as a DAQ shifter or together with the DAQ team.
To try the software without any board, follow the [quick start](../docs/quick-start.md) instead.

Run the commands from the top directory of e88daq.
They need the board tools built by `amaneq/build-control-tools.sh` and the host-specific settings in `config/local/` (see [config/README.md](../config/README.md)).


## Common tasks

### Set up the shell

Load the NestDAQ settings and name the board tools, once in each new shell.

```bash
set -a; . config/local/nestdaq.env; set +a
CTL=<work-dir of amaneq/build-control-tools.sh>
READER=$CTL/hul-common-lib/install/bin/read_register
WRITER=$CTL/hul-common-lib/install/bin/write_register
SET_HBFSTATE=$CTL/hul-common-lib/install/bin/set_hbfstate
INITIALIZE=$CTL/amaneq-soft/install/StrHRTDC/bin/initialize
RECONFIG_FPGA=$CTL/hul-common-lib/install/bin/reconfig_fpga
```

Replace `<work-dir of amaneq/build-control-tools.sh>` with the directory in which that script built the tools.

### Check the boards

1. Read every board listed in the *setup file* and see whether it is ready.

   ```bash
   run-control/daqctl.py status --reader "$READER" --out <new-dir>
   ```

   `<new-dir>` is a directory that does not exist yet.
   The result, every command and every response go to `report.json` there.

2. Read the summary that the command prints.
   `"result": "READY"` means every board answered, every link is up and the root HBF is off.
   `"ready"` under `boards` says whether each board is ready to take data.
   `"result": "FAIL_STOP"` means the check stopped; `error` says why.

### Prepare the boards

Do this after power-up or a reset, when `status` shows a board that is not ready.

1. Initialize the HR-TDC boards that are not ready.

   ```bash
   run-control/daqctl.py prepare --reader "$READER" --initialize "$INITIALIZE" --out <new-dir>
   ```

   On the session page, the **Prepare boards** button runs the same command.

2. Check that the summary says `"result": "READY"`.

### Take runs from the session page

1. On the session page, choose the recording mode. **Filter only** is selected by default.
2. Check the run number. The page proposes the latest used run number plus one.
3. Press **Start session**. The page checks that no other session or board-touching process is running and that the run file does not exist. Then it starts `daqctl.py run --webctl`.
4. Follow **Open the controller** to the controller page, and initialize the devices (**INIT DEVICE**, then **INIT TASK**).
5. Press **RUN** to start a run and **STOP** to end it. Repeat as often as needed; change the run number in the page between runs.
6. Press **END PROCESS** to end the session.

The [session page](docs/session-page.md) explains the recording modes, the run number and the buttons.

### Refresh the run list index

After a run or a session, rewrite the table of all runs in the data directory.

```bash
python3 run-control/runlist-index.py DATA_DIR
```

Replace `DATA_DIR` with the data directory. The table is `DATA_DIR/runlist/index.md`; see [run list](docs/run-list.md).

### Sharing board access with the scaler monitor

When the mezzanine scaler monitor also reads the boards, give `daqctl.py` the same lock file with `--board-lock <file>`.
See [sharing board access with the scaler monitor](docs/daqctl.md#sharing-board-access-with-the-scaler-monitor).


## When something goes wrong

### A session does not end

Use STOP and the normal **END PROCESS** first.
If a device is missing or stalled, use the **Force** check box next to **END PROCESS**.
It interrupts the whole session: read [ending a stuck session](docs/session-page.md#ending-a-stuck-session) before you use it.

### HR-TDC data are shifted by whole heartbeat frames

Reload all AMANEQ boards with `daqctl.py reconfig`, or with the **Reconfigure all AMANEQ boards** button of the session page.
Read [reload the AMANEQ boards](docs/daqctl.md#reload-the-amaneq-boards-reconfig) first: some options can leave a board stuck until a power cycle.

### Alarm recovery

A session that follows E16 automatically can also reload the boards by itself after an alarm.
See [alarm recovery](docs/alarm-recovery.md).

### A run does not start

`daqctl.py run` refuses a checkout that is not a clean release, and stops at any unexpected board response.
See the [release check](docs/daqctl.md#release-check) and [read the result](docs/daqctl.md#read-the-result).


## More details

| I want to ... | Read |
|---|---|
| know every action and option of `daqctl.py` | [daqctl.py](docs/daqctl.md) |
| understand the session page, its buttons and recording modes | [Session page](docs/session-page.md) |
| read or check the run list entries | [Run list](docs/run-list.md) |
| see which processes read the data disk during a run | [Disk guard](docs/disk-guard.md) |
| copy the run list to a Google spreadsheet | [Google Sheets](docs/google-sheets.md) |
| post run start and stop messages to Discord | [Discord notifications](docs/discord.md) |
| let E88 runs follow the E16 runs automatically | [Auto sync mode (E16)](docs/e16-auto-sync.md) |
| reload the boards automatically after an alarm | [Alarm recovery](docs/alarm-recovery.md) |
| send the E16 run state to the session server | [Publishing the E16 status](docs/e16-status-publishing.md) |


## Files

| File | Purpose |
|---|---|
| `daqctl.py` | Checks, prepares and reloads the boards; takes runs |
| `session-server.py` | Serves the session page |
| `runlist-index.py` | Writes the table of all runs |
| `disk-guard.py` | Reports processes that use the data disk during a run |
| `run_sheet.py` | Copies run list entries to Google Sheets |
| `run_discord.py` | Posts run start and stop to Discord |
