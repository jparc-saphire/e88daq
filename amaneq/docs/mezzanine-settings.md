# Mezzanine settings

This page explains how to read, check and set the polarity inversion of the HR-TDC mezzanines with `mznctl.py`.

[Back to the AMANEQ README](../README.md).
For words such as *mezzanine*, *register*, *leading edge* or *ToT*, see the [glossary](../../docs/glossary.md).


## What the setting does

With the firmware without ToT (time over threshold), bit 2 of the control register (value 0x4) swaps leading and trailing edges of the 32 channels of one mezzanine.
This is the polarity inversion.

The bit returns to 0 when the mezzanine FPGA is reloaded and at every `sync_reset`.
So run `set` (or `check`) before every run.


## What mznctl.py reads

`mznctl.py` works on the mezzanines named in a configuration file (template: `../../config/mezzanines.yaml.example`).

For each of them it reads two registers:

- the firmware version (0xE010)
- the control register (0x2010)

It uses amaneq-soft's `read_mzn_register` and `write_mzn_register`.
They are built by [build-control-tools.sh](control-tools.md).


## Fill in the configuration

The configuration has to be complete:

- Every HR-TDC board of the setup is listed.
- Every listed mezzanine has an explicit `inversion` (0 or 1).

Otherwise `check`, `set` and `daqctl run` refuse.
`survey` only reports it.


## Run the commands

```bash
mznctl.py survey --manifest <setup.yaml> --config <mezzanines.yaml> --reader <read_mzn_register> --out <new-dir>   # read only
mznctl.py check  ... same options                                                                                    # read only; exit 1 if it differs from the configuration
mznctl.py set    ... --writer <write_mzn_register> --yes                                                             # writes
```

| Command | Board access | Result |
|---|---|---|
| `survey` | read only | reports the readings |
| `check` | read only | exit 1 if the readings differ from the configuration |
| `set` | **writes** | sets the inversions and reads them back |

The placeholders are:

- `<setup.yaml>`: the setup file with the boards and their addresses.
- `<mezzanines.yaml>`: your copy of the mezzanine configuration.
- `<read_mzn_register>`, `<write_mzn_register>`: the amaneq-soft tools.
- `<new-dir>`: a new directory for the report.

Every command leaves `<new-dir>/report.json` (readings, written values, problems).

To share the boards with the scaler monitor, add `--board-lock <file>`; see [the board lock](scaler-monitor.md#share-the-boards-with-other-tools).


## How set writes

`set` changes bit 2 only.
It reads the register, changes the bit and writes it back (read-modify-write), so bit 0 and 1 keep their values.
Then it reads back.

`set` refuses before the first write if an inversion is requested on a mezzanine whose firmware is not the one without ToT.


## Use them from daqctl

`daqctl.py status|run --mezzanines <config> --mzn-reader <read_mzn_register>` reads the same registers (read only) and puts them in the report.

`run` refuses when a configured inversion differs.
The readings go to the run list entry (`daq.samplers[].mezzanines`).

With `--mzn-writer <write_mzn_register>`, `run` sets the inversions itself when they are the only difference.
See [run-control/README.md](../../run-control/README.md).
