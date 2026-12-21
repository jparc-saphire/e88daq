# Releases

This page describes how a release is checked before tagging and how it is put in place on the DAQ host.

[Back to the tools README](../README.md)

If a word on this page is new to you, look it up in the [glossary](../../docs/glossary.md).


## What a release is

A *release* is a version of this repository marked with a Git tag such as `v1.1.26`.
The DAQ hosts run only releases.

Two tools handle releases:

- `tools/prerelease.sh` checks the repository before you make a tag.
- `e88-release` puts a tagged release in place on the DAQ host, and goes back to the previous one.


## Check filter access

For releases with the `online-filter` submodule, the account preparing a release and the deployment account both need SSH read access to [nestdaq-filter](https://github.com/jparc-saphire/nestdaq-filter). Check access with `git ls-remote git@github.com:jparc-saphire/nestdaq-filter.git HEAD` before scheduling the update.

Use the current `tools/e88-release` on the deployment host. Earlier copies omit the filter from the submodule list. The current script also accepts older tags with the filter sources directly in the tree.

## Check the repository before tagging

```bash
tools/prerelease.sh vX.Y.Z
```

Replace `vX.Y.Z` with the new tag name.

It checks, before a tag is made:

- the tag name is free;
- the tree is clean and pushed;
- the submodules are at the recorded commits;
- the shell scripts parse;
- the Python tests pass.

Nothing is changed.

**Expected:** every check prints `ok`, and the last line starts with `ready:` followed by the commands that make and push the tag.

**If it fails:** the failed check prints `FAIL` with the end of its output, and the last line is `NOT READY`.


## Install a release on the DAQ host

`e88-release` runs on the DAQ host.
Install it as `/opt/e88daq/bin/e88-release`.

```bash
e88-release status
e88-release deploy <tag>
e88-release rollback
```

`<tag>` is the tag of the release, for example `v1.1.26`.

| Command | What it does |
|---|---|
| `status` | shows what is running and which release is current (read only) |
| `deploy <tag>` | puts a tagged release in place |
| `rollback` | goes back to the previous release |
| `restart-session` | does only the restart of the session page |
| `use-config <file>` | replaces `config/session.env` by a `session*.env` file from the shared directory, keeps the old one as a backup, and restarts the session page |
| `sync` | copies the records kept on the DAQ host to a shared directory |
| `stop-session` | ends the running DAQ session |

### What deploy does

`deploy` takes these steps:

1. Clone the tag.
2. Build it.
3. Check it.
4. Make it read-only.
5. Switch the link `current` to it.
6. Restart the session page.

### Safety

It refuses to run while a DAQ session or any DAQ process is running.

It removes a half-built release on failure, and it logs every call.

### How the session page is restarted

The session page runs as a service (a program kept running by the system) of the DAQ user, with `Restart=on-failure`.
This setting makes the system start the program again when it ends with a failure.

It is restarted by killing its main process, so no root and no sudoers entry (permission to run commands as root) are needed.
`restart-session` does only the restart.

### Copy the records to the shared directory

`sync` copies the records kept on the DAQ host (`state/`, `config/`) to a shared directory.

- It copies one way.
- It deletes nothing.
- It leaves out files above 200 MB.

`deploy` and `stop-session` call it at the end.

The records are written on the local disk on purpose, so that a stalled shared disk cannot stop the DAQ.

### Settings

See the header of the script (`tools/e88-release`) for the environment variables.
