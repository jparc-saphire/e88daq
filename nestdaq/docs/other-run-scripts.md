# Other run scripts

This page describes the older run scripts that read one board per chain.

[Back to the nestdaq README](../README.md)

## One board

- `scripts/run-board-chain.sh` — one board: `AmQStrTdcSampler` → `STFBuilder` → `FileSink`.

## One chain per board

- `scripts/run-separate-stf.py` — one `run-board-chain.sh` per board and one shared HBF window from the root
  (the older layout with a separate file per board).
