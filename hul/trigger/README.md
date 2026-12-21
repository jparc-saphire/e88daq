# hul/trigger

This directory holds the settings of the HUL trigger board and the tools that write them to the board and check what the board reads back.

The HUL trigger board is an FPGA board that forms the trigger signals of E88 from the detector signals.
Its settings are *registers* that are written over the network with RBCP.

[Back to the README](../../README.md) · [Back to hul/](../README.md) · New words: [glossary](../../docs/glossary.md)

## Where the parts come from

The control software is [jparc-saphire/hul-trigger](https://github.com/jparc-saphire/hul-trigger) (the *upstream* repository).
It is kept here as a submodule at a pinned commit, in `hul-trigger/`. The FPGA firmware is not kept here.

## Build the programs

Building talks to no board.

1. Fetch the submodule, if the repository was cloned without `--recurse-submodules`:

   ```bash
   git submodule update --init hul/trigger/hul-trigger
   ```

2. Copy the settings template, then fill in the board address in the copy:

   ```bash
   cp config/hul-trigger.env.example config/local/hul-trigger.env
   ```

3. Load the settings and build:

   ```bash
   set -a; . config/local/hul-trigger.env; set +a
   hul/trigger/build-tools.sh
   ```

Rebuild after changing the address or updating the submodule.
What the build does: [docs/using-the-tools.md](docs/using-the-tools.md#what-the-build-does).

## Write settings to the board

The commands marked **writes to the board** change the board; the others do not.

1. Load the settings:

   ```bash
   set -a; . config/local/hul-trigger.env; set +a
   ```

2. Check the parameter file. This needs no board access:

   ```bash
   hul/trigger/trgctl.py check register hul/trigger/param/scor.txt
   ```

3. Read the firmware version. This only reads from the board:

   ```bash
   hul/trigger/trgctl.py version --out <new-dir>
   ```

4. Write the register settings (**writes to the board**):

   ```bash
   hul/trigger/trgctl.py write register hul/trigger/param/scor.txt --out <new-dir>
   ```

5. Write the NIM output settings (**writes to the board**):

   ```bash
   hul/trigger/trgctl.py write nimio hul/trigger/param/nimio.txt --out <new-dir>
   ```

`<new-dir>` is a new directory for the record of this command; it must not exist yet.
Use a different one for each command.
NIM is the standard of the logic signals on the front panel; the board has four NIM outputs, NIM OUT 1 to 4.

## More details

| I want to ... | Read |
|---|---|
| see what each file of this directory is | [docs/using-the-tools.md](docs/using-the-tools.md#what-is-in-this-directory) |
| know what `check` and `write` do, and when the tools refuse to run | [docs/using-the-tools.md](docs/using-the-tools.md) |
| use another build, or record each write for the run list | [Options](docs/using-the-tools.md#options) |
| run the programs by hand | [docs/using-the-tools.md](docs/using-the-tools.md#run-the-programs-by-hand) |
| know what each parameter file sets | [docs/parameter-files.md](docs/parameter-files.md) |

## Run the tests

`tests/test_hul_trigger.py` (at the top of the repository) checks `check` without any program.

With programs built for `127.0.0.1` in a separate directory, it also writes and reads back every file in `param/`.
It does so through a loopback RBCP responder, `tests/fake_rbcp.py`: a small program on the local host that answers like a board.

```bash
HUL_TRIGGER_IP=127.0.0.1 hul/trigger/build-tools.sh <dir>
HUL_TRIGGER_TEST_SOFTWARE=<dir> python3 -m unittest tests.test_hul_trigger
```

`<dir>` is a new directory for this test build.
Run both lines from the top of the repository.

## Status

The HUL trigger tools write and read back the registers.
They have been tested against a loopback responder and on the board, where every read-back value matched.
