# Mezzanine settings

This page explains how to read, check and set the control register of the HR-TDC mezzanines.

[Back to the AMANEQ README](../README.md)

`mznctl.py` reads, for the mezzanines named in a configuration file (`../config/mezzanines.yaml.example`), the firmware
version (0xE010) and the control register (0x2010), using amaneq-soft's `read_mzn_register` and `write_mzn_register`.

```bash
mznctl.py survey --manifest <setup.yaml> --config <mezzanines.yaml> --reader <read_mzn_register> --out <new-dir>   # read only
mznctl.py check  ... same options                                                                                    # read only; exit 1 if it differs from the configuration
mznctl.py set    ... --writer <write_mzn_register> --yes                                                             # writes
```

- With the firmware without ToT, bit 2 of the control register (value 0x4) swaps leading and trailing edges of the 32 channels
  of one mezzanine. It returns to 0 when the mezzanine FPGA is reloaded and at every `sync_reset`, so run `set` (or `check`) before every run.
- `set` changes bit 2 only (read-modify-write; bit 0 and 1 keep their values), reads back, and refuses before the first write if
  an inversion is requested on a mezzanine whose firmware is not the one without ToT. The configuration has to be complete: every HR-TDC board of the setup is listed and every listed mezzanine has an explicit `inversion` (0 or 1), otherwise `check`, `set` and `daqctl run` refuse (`survey` only reports it).
- Every command leaves `<new-dir>/report.json` (readings, written values, problems).
- `daqctl.py status|run --mezzanines <config> --mzn-reader <read_mzn_register>` reads the same registers (read only), puts them in the report,
  and `run` refuses when a configured inversion differs. The readings go to the run list entry (`daq.samplers[].mezzanines`).
  With `--mzn-writer <write_mzn_register>`, `run` sets the inversions itself when they are the only difference (see `../run-control/README.md`).
