# Board health monitor

This page explains the optional part of the [scaler monitor](scaler-monitor.md) that reads the temperatures and voltages of the boards.

[Back to the AMANEQ README](../README.md).
For words such as *FPGA*, *mezzanine* or *register*, see the [glossary](../../docs/glossary.md).


## What it reads

The optional `board_health` configuration adds slow XADC polling with `amq-board-health`.
XADC is the analog-to-digital converter inside the FPGA that measures its temperature and supply voltages.
`amq-board-health` is built by [build-control-tools.sh](control-tools.md).

Explicit manifest board names select base FPGAs and their configured mezzanines.
The manifest is the setup file, which lists the boards.

Base temperature, VCCINT and VCCAUX and mezzanine temperature are exported as `e88_amaneq_board_*`.
VCCINT and VCCAUX are two supply voltages of the FPGA.

Mezzanine voltage rails are unverified and omitted; `voltage_supported=0` identifies them.


## Before you enable it

The reader selects DRP read mode/address and executes reads.
It never writes DRP data or changes alarm thresholds.
DRP (dynamic reconfiguration port) is the register interface through which the XADC is read.

Coordinate this separate hardware operation before enabling it.

The collector shares its board lock across both polling threads and cooperating local/NFS processes.
See [the board lock](scaler-monitor.md#share-the-boards-with-other-tools).


## Read the results

Failed/blocked reads remove values, while `sample_age_seconds` tracks the last successful sample.

Raw readings use separate daily `amaneq-board-*.jsonl` files.

Board health appears on its own Grafana dashboard.
UI labels Mezzanine up/down correspond to the stable internal slot identifiers `up`/`low`, respectively.
