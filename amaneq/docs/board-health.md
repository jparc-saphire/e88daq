# Board health monitor

This page explains the optional slow monitor of board temperatures and voltages.

[Back to the AMANEQ README](../README.md)

- The optional `board_health` configuration adds slow XADC polling with `amq-board-health`, built by
  `build-control-tools.sh`. Explicit manifest board names select base FPGAs and their configured mezzanines.
  The collector shares its board lock across both polling threads and cooperating local/NFS processes.
  Base temperature, VCCINT and VCCAUX and mezzanine temperature are exported as `e88_amaneq_board_*`.
  The reader selects DRP read mode/address and executes reads, but never writes DRP data or changes alarm thresholds.
  Coordinate this separate hardware operation before enabling it. Mezzanine voltage rails are unverified and
  omitted; `voltage_supported=0` identifies them. Failed/blocked reads remove values, while `sample_age_seconds`
  tracks the last successful sample. Raw readings use separate daily `amaneq-board-*.jsonl` files.
  Board health appears on its own Grafana dashboard. UI labels Mezzanine up/down correspond to the stable
  internal slot identifiers `up`/`low`, respectively.
