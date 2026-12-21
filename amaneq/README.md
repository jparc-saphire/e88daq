# amaneq

This part holds the tools and settings for the AMANEQ boards: the MIKUMARI root, the HR-TDC boards (Str-HRTDC firmware) and the B2TT trigger receiver.

[Back to the e88daq README](../README.md).
If a word is new to you, look it up in the [glossary](../docs/glossary.md).


## Read or write

Some commands below only read the boards.
Others **write** to the boards, that is, they change board registers.
Each task says which kind it is.

Tools that access the boards share one lock file, so that only one of them talks to a board at a time.
See [the board lock](docs/scaler-monitor.md#share-the-boards-with-other-tools).


## Common tasks

Run the commands from the top directory of the repository.
Copy the settings templates from `config/*.example` to `config/local/` first (see [config/README.md](../config/README.md)).


### 1. Build the control tools (no board access)

This builds the programs that read and write the board registers, at pinned versions.

```bash
amaneq/build-control-tools.sh <work-dir>
```

`<work-dir>` is a directory outside this repository for the sources, builds and installed tools.

**Expected:** the script prints the SHA-256 checksum of every installed tool.
Record the checksums of the build used on the DAQ host.
Details: [Build the control tools](docs/control-tools.md).


### 2. Check the mezzanine settings (read only)

The polarity inversion of each HR-TDC mezzanine returns to 0 when its FPGA is reloaded and at every `sync_reset`.
Check it before every run.

```bash
python3 amaneq/mznctl.py check --manifest <setup.yaml> --config <mezzanines.yaml> --reader <read_mzn_register> --out <new-dir>
```

`<setup.yaml>` and `<mezzanines.yaml>` are your copies of the setup file and of `config/mezzanines.yaml.example`.
`<read_mzn_register>` is the amaneq-soft tool built in step 1.
`<new-dir>` is a new directory for the report.

**Expected:** exit status 0 when the boards match the configuration, 1 when they differ.
`survey` instead of `check` only reports, without comparing.
Details: [Mezzanine settings](docs/mezzanine-settings.md).


### 3. Set the mezzanine settings (writes)

This writes the polarity inversion of the configuration to the mezzanines and reads it back.

```bash
python3 amaneq/mznctl.py set --manifest <setup.yaml> --config <mezzanines.yaml> --reader <read_mzn_register> --writer <write_mzn_register> --out <new-dir> --yes
```

**Expected:** `<new-dir>/report.json` lists the readings and the written values.
`daqctl.py run` can do this step itself; see [Mezzanine settings](docs/mezzanine-settings.md#use-them-from-daqctl).


### 4. Run the mezzanine scaler monitor (reads the boards)

The monitor counts the hits on every HR-TDC channel at a fixed period and serves the counts to Prometheus, a monitoring server.

```bash
python3 amaneq/monitor/amaneq-monitor.py once --config config/local/amaneq-monitor.yaml
python3 amaneq/monitor/amaneq-monitor.py serve --config config/local/amaneq-monitor.yaml
```

`once` reads one time and prints the record and the metrics.
`serve` keeps reading until it is stopped.
Details: [Mezzanine scaler monitor](docs/scaler-monitor.md).


### 5. Count missing heartbeat-frame records in a file (no board access)

This reads a recorded, unfiltered run file and counts heartbeat-frame records that are missing or duplicated.
See [Missing and duplicated heartbeat-frame records](docs/heartbeat-records.md).


## More details

| Topic | Page |
|---|---|
| Build the control tools | [control-tools.md](docs/control-tools.md) |
| Polarity inversion of the HR-TDC mezzanines | [mezzanine-settings.md](docs/mezzanine-settings.md) |
| Scaler monitor, metrics and the board lock | [scaler-monitor.md](docs/scaler-monitor.md) |
| Board temperatures and voltages | [board-health.md](docs/board-health.md) |
| Radiation-induced FPGA errors (SEM) | [sem-monitor.md](docs/sem-monitor.md) |
| Alarms posted to Discord | [discord-alerts.md](docs/discord-alerts.md) |
| Detector names for board channels | [detector-names.md](docs/detector-names.md) |
| Missing and duplicated heartbeat-frame records | [heartbeat-records.md](docs/heartbeat-records.md) |


## Not yet available

Channel masks, thresholds, pairing bypass, and ToT filter settings, and tools to read them back, will be added here.

Firmware is not kept in this repository.
