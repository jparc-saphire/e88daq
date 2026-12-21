# Optional run summary in Google Sheets

This page describes `run_sheet.py`, an optional worker that copies the run list entries into a Google spreadsheet.
Read it if the shift keeps a run summary in Google Sheets and you want the DAQ fields filled in automatically.

[Back to the run-control README](../README.md) · If a word is new to you, look it up in the [glossary](../../docs/glossary.md).


## What it does

An independent worker can mirror run list entries in either recording mode.
It never opens the data files or sends snapshots.
No Google credentials are needed by the DAQ.

With E16_SOURCE=export the run hook saves the observed E16 number at RUN when the local export is fresh (within three seconds) and RUNNING.
Otherwise it stays UNBOUND.
See [publishing the E16 status](e16-status-publishing.md) for the export.


## Values you need

The commands below use these shell variables:

| Variable | Meaning |
|---|---|
| `COPY_ID` | The spreadsheet ID |
| `CLIENT` | The OAuth client JSON file (personal account only) |
| `TOKEN` | A new path for the token file, in a private directory outside the checkout |
| `RUNLIST` | The runlist directory |
| `FIRST` | The first run approved for export |

The tab ID is given with `--gid`.
Keep COPY_ID, the tab ID and the credential paths outside Git.


## Set up access to Google

Enable the Sheets API in Google Cloud.
Choose one authentication method: a personal account or a service account.

### Personal account

Use a private Linux account with a local browser and read access to the run list.
Never leave personal credentials on a shared DAQ login.

1. Install PyYAML and google-auth-oauthlib in a separate virtual environment.
2. Configure the OAuth consent screen (OAuth is Google's way to grant a program access to an account).
3. Add the user as a test user for external testing.
4. Download a Desktop app OAuth client JSON as CLIENT.
5. Set TOKEN to a new path in a private directory outside the checkout.
6. Log in:

   ```sh
   python3 run-control/run_sheet.py --spreadsheet "$COPY_ID" --gid 0 --login "$CLIENT" --token "$TOKEN"
   ```

Select the intended editor account in the browser.
This setup step does not read or write the spreadsheet.

### Log in from a remote machine

For a private remote login, forward the same free loopback port on both machines with `ssh -L localhost:PORT:localhost:PORT USER@HOST` (replace the placeholders).

1. Add `--login-port PORT` to the login command on the remote machine.
2. Open the newly printed localhost URL on the local computer within five minutes. It redirects to Google.
3. Check the terminal for the final result. Unrelated requests do not end the wait.

Keep that terminal open and private.
The token remains on the remote machine.
Anyone able to use that remote OS account could use the grant.

### Protect the token

The token file is private to the OS user and includes the destination ID and tab.
The worker rejects other destinations.

This is an application check only.
The Google Sheets scope allows access to all spreadsheets available to the account.
Protect the file accordingly.

The Google client refreshes access automatically while the grant remains valid.
External projects in Testing have a seven-day refresh token lifetime for this scope.
If revoked or expired, authorize again to a new path and restart the worker.
See [Google's expiration rules](https://developers.google.com/identity/protocols/oauth2#expiration).

### Service account

Alternatively, share only the copy with a dedicated service account as Editor.
Keep its key private outside Git and use --key instead of --token below.


## Preview the rows

Set RUNLIST to the runlist directory and FIRST to the first run approved for export.
Preview a synthetic run list against the copy first.

```sh
python3 run-control/run_sheet.py "$RUNLIST" --first "$FIRST" --spreadsheet "$COPY_ID" --gid 0 --token "$TOKEN"
```

A preview reads the sheet only if there is a matching local entry.
It prints counts without sending the run fields.
Check the row before enabling writes.


## Write the rows

Append --apply for one pass, or --apply --watch to check for changes every five seconds.

Review comments for sharing before enabling this feature.
Prepare more numbered rows before the sheet fills.

### Which cells it fills

The worker matches B by run number, or takes the next prepared row with an ID in A after the last used run.

It fills only empty cells:

| Column | Contents |
|---|---|
| B | Run |
| C | E16 run number |
| D | Start |
| E | Stop, on completion |
| G | DAQ comment, as literal text |

Times are JST (Japan Standard Time).
Existing formulas, presets and manual notes are left alone.

### Rules for a safe sheet

- Use one writer per copy.
- Keep rows in place.
- Avoid simultaneous edits to the output cells between its read and update.

### Failures and restarts

Watch mode retries failures after a minute in run order.
Restarting rechecks entries from FIRST, including completed runs missed during downtime.

A header mismatch, duplicate run or unavailable row requires manual correction.
Run once without --watch for diagnostics.
