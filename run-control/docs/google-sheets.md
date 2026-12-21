# Optional run summary in Google Sheets

This page describes the optional copy of the run list to Google Sheets.

[Back to the README](../README.md)

With E16_SOURCE=export the run hook saves the observed E16 number at RUN when the local
export is fresh (within three seconds) and RUNNING. Otherwise it stays UNBOUND.
An independent worker can mirror run list entries in either recording mode. It never opens
the data files or sends snapshots. No Google credentials are needed by the DAQ.

Enable the Sheets API in Google Cloud. Choose one authentication method.
Keep COPY_ID (the spreadsheet ID), the tab ID (--gid) and credential paths outside Git.

**Personal account.** Use a private Linux account with a local browser and read access to
the run list. Never leave personal credentials on a shared DAQ login. Install PyYAML and
google-auth-oauthlib in a separate virtual environment. Configure the OAuth consent screen,
add the user as a test user for external testing and download a Desktop app OAuth client
JSON as CLIENT. Set TOKEN to a new path in a private directory outside the checkout.

```sh
python3 run-control/run_sheet.py --spreadsheet "$COPY_ID" --gid 0 --login "$CLIENT" --token "$TOKEN"
```

For a private remote login, forward the same free loopback port on both machines
with `ssh -L localhost:PORT:localhost:PORT USER@HOST` (replace the placeholders).
Add `--login-port PORT` to the login command on the remote machine. Open the
newly printed localhost URL on the local computer within five minutes. It redirects
to Google. Unrelated requests do not end the wait. Check the terminal for the final result. Keep that terminal open
and private. The token remains on the remote machine. Anyone able to use that
remote OS account could use the grant.

Select the intended editor account in the browser. This setup step does not read or write
the spreadsheet. The token file is private to the OS user and includes the destination ID
and tab. The worker rejects other destinations. This is an application check only. The
Google Sheets scope allows access to all spreadsheets available to the account. Protect
the file accordingly. The Google client refreshes access automatically while the grant
remains valid. External projects in Testing have a seven-day refresh token lifetime for
this scope. If revoked or expired, authorize again to a new path and restart the worker.
See [Google's expiration rules](https://developers.google.com/identity/protocols/oauth2#expiration).

**Service account.** Alternatively, share only the copy with a dedicated service account
as Editor. Keep its key private outside Git and use --key instead of --token below.

**Preview.** Set RUNLIST to the runlist directory and FIRST to the first run approved
for export. Preview a synthetic run list against the copy first. A preview reads the
sheet only if there is a matching local entry. It prints counts without sending the run
fields. Check the row before enabling writes.

```sh
python3 run-control/run_sheet.py "$RUNLIST" --first "$FIRST" --spreadsheet "$COPY_ID" --gid 0 --token "$TOKEN"
```

Append --apply for one pass or --apply --watch to check for changes every five seconds.
Use one writer per copy. Keep rows in place and avoid simultaneous edits to the output cells
between its read and update. The worker matches B by run number, or takes the next prepared
row with an ID in A after the last used run. It fills only empty B (run), C (E16), D (start),
G (DAQ comment as literal text) and, on completion, E (stop). Times are JST. Review comments
for sharing before enabling this feature. Existing formulas, presets and manual notes are
left alone. Prepare more numbered rows before the sheet fills. Watch mode retries failures
after a minute in run order. Restarting rechecks entries from FIRST, including completed runs
missed during downtime. A header mismatch, duplicate run or unavailable row requires manual
correction. Run once without --watch for diagnostics.
