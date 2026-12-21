# Releases

This page describes how a release is checked before tagging and how it is put in place on the DAQ host.

[Back to the tools README](../README.md)

- `prerelease.sh vX.Y.Z` — checks before a tag is made: the tag name is free, the tree is clean and pushed, the submodules are at the recorded
  commits, shell scripts parse, the Python tests pass. Nothing is changed.
- `e88-release status|deploy <tag>|rollback` — on the DAQ host, puts a tagged release in place (clone, build, check, read-only, switch
  `current`, restart the session page) and goes back to the previous one. It refuses to run while a DAQ session or any DAQ process is running, removes a
  half-built release on failure, and logs every call. Install it as `/opt/e88daq/bin/e88-release`. The session page service (run by the DAQ user, `Restart=on-failure`) is restarted by killing its
  main process, so no root and no sudoers entry are needed; `restart-session` does only the restart. `sync` copies the records kept on the DAQ host (`state/`, `config/`) to a shared directory, one way,
  without deleting anything and without files above 200 MB; `deploy` and `stop-session` call it at the end. The records are written on the local disk on purpose, so that a stalled shared disk cannot stop the DAQ. See the header of the script for the environment variables.
