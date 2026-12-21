# Other run scripts

This page describes two older run scripts that read one board per chain.

The default chain, which reads all boards together, is described in [The time-frame chain launcher](run-timeframe-chain.md).

[Back to the nestdaq README](../README.md)

If a word is new to you, look it up in the [glossary](../../docs/glossary.md).


## Read one board

`scripts/run-board-chain.sh` runs a chain for one board:

```
AmQStrTdcSampler → STFBuilder → FileSink
```


## Read several boards with one chain each

`scripts/run-separate-stf.py` starts one `run-board-chain.sh` per board.

All boards share one HBF window from the MIKUMARI root.
An *HBF window* is the time in which the heartbeat state of the root is on, so that the boards send data.
This is the older layout, with a separate file per board.
