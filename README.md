# e88daq

e88daq is the data acquisition (DAQ) software of the J-PARC E88 experiment.

It reads the front-end boards, builds time frames from their data, writes run files, and controls the runs.
The DAQ hosts run it directly from a tagged release of this repository.

If a word on this page is new to you, look it up in the [glossary](docs/glossary.md).


## Who this is for

- **New members** who want to understand how the E88 DAQ works and try the tools without touching the hardware.
  Start with the [quick start](docs/quick-start.md).

- **DAQ shifters and operators** who prepare the boards and take runs.
  Read [run control](run-control/README.md).

- **Developers** who change the DAQ software.
  Read [how the DAQ works](docs/how-it-works.md) first, then the README of the part you change.


## Status

As of 2026-12-21:

- All runs of the 2026 November–December beamtime from run 100 (2026-12-03) to run 709 (2026-12-21) were taken with this software.
  Each run used a tagged release, from `v0.1.6` to `v1.1.26`, and the run list records the release of every run.

- At the end of the beamtime the DAQ used ten AMANEQ boards: one MIKUMARI root, one trigger receiver, seven HR-TDC boards and one radiation monitor.
  Nine of them (all except the root) send data.

- Online filters, the live monitor and the web pages for run control were used in production.

Parts that are not finished are listed under [Not yet available](#not-yet-available).


## Documentation

| I want to ... | Read |
|---|---|
| look up a word or an abbreviation | [Glossary](docs/glossary.md) |
| try the software without any board | [Quick start](docs/quick-start.md) |
| understand how data flows from the boards to a file | [How the DAQ works](docs/how-it-works.md) |
| build NestDAQ and the E88 devices | [nestdaq/README.md](nestdaq/README.md) |
| check the boards and take runs | [run-control/README.md](run-control/README.md) |
| configure or monitor the AMANEQ boards | [amaneq/README.md](amaneq/README.md) |
| set the HUL trigger and the matrix trigger | [hul/README.md](hul/README.md) |
| choose or change an online filter | [online-filter/README.md](https://github.com/jparc-saphire/nestdaq-filter/blob/7200d4e0514fee9048345c15dfd966461b5f5e8b/README.md) |
| check a recorded file, or diagnose the network and the disk | [tools/README.md](tools/README.md) |
| make or install a release | [Releases](tools/README.md#releases) |
| run the unit tests | [tests/README.md](tests/README.md) |
| fill in the host-specific settings | [config/README.md](config/README.md) |
| read what happened on a given day of data taking | [Logbook](docs/logbook/) |


## Shortest path

You need Git and Python 3.8 or newer with PyYAML. No board and no NestDAQ installation are needed for these steps.

```bash
git clone https://github.com/jparc-saphire/e88daq.git
cd e88daq
git submodule update --init --recursive online-analyzer hul/trigger/hul-trigger hul/mtx/hul-mtx3d
python3 -m unittest discover -s tests
```

The last line runs the unit tests. It ends with `OK` when everything works.

The [quick start](docs/quick-start.md) explains each step and continues with a recorded run file.


## Repository layout

```
e88daq/
├── nestdaq/          builds NestDAQ and runs the chain of DAQ processes
├── run-control/      checks the boards and takes runs (daqctl.py, session page)
├── amaneq/           tools and settings for the AMANEQ boards
├── hul/              tools and settings for the HUL trigger and the matrix trigger
├── online-filter/    nestdaq-filter (pinned submodule, requires SSH access)
├── online-analyzer/  live monitor (a separate repository, pinned as a submodule)
├── tools/            offline checks, diagnostics, releases, data copy
├── tests/            unit tests (no board needed)
├── config/           templates of the host-specific settings
├── manifests/        pinned versions of the software used from other repositories
└── docs/             quick start, glossary, how the DAQ works, logbook
```

Software developed in other repositories (FPGA firmware, NestDAQ, the online analyzer) is not copied here.
Its exact version is pinned in `manifests/` or as a submodule, so one commit of this repository identifies everything used in a run.


## Requirements

- Linux (the DAQ hosts run a RHEL-compatible distribution).
- Git and Python 3.8 or newer with PyYAML, for the tests and the offline tools.
- A C++ compiler, CMake and the other programs that `nestdaq/scripts/check-prerequisites.sh` looks for, to build NestDAQ and the devices ([building NestDAQ](nestdaq/docs/building.md)).
- Network access to the boards, only for taking real data.


## Host-specific settings

Never commit IP addresses, MAC addresses, host names, ports, passwords, keys or data files.

Copy a template from `config/*.example` to `config/local/`, which Git ignores, and edit the copy there.
See [config/README.md](config/README.md).


## Not yet available

- `nestdaq/topology/` does not yet hold alternative device chains; the chain is set by the setup file instead.
- Saving the HUL matrix trigger settings with each run is not automatic yet. The HUL trigger settings are saved.


## Contact and license

Questions and problems: open an issue in this repository.

The web controller page `nestdaq/webctl/daq-webctl.html` is based on the NestDAQ page and keeps its MIT License (`nestdaq/webctl/LICENSE-nestdaq`).
