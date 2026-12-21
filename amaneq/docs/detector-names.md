# Detector names from runtime parameters

This page explains how the scaler monitor labels board channels with detector names.

[Back to the AMANEQ README](../README.md)

Set `param_index`, `param_run` and explicit `slot_channel_offsets` in the collector settings to use the parameter
index and channel-map v1 format. The run is a reference for selecting the wiring version; it does not track the
current DAQ run automatically. Verify which physical mezzanine supplies board channels 0..31 and 32..63.
The private parameter files stay outside this repository. They are read at startup, and their hashes, chosen run
and slot offsets are recorded with the raw snapshots. Restart to change the map.

`e88_amaneq_channel_info{board,slot,ch,mapped,detector,module,layer,segment,side,name,plane}` is a mapping gauge.
Join it to the existing raw channel-rate series in Grafana. This preserves the board view and avoids confusing
unmapped inputs with zero-rate detector channels. Plane names are detector/module/layer keys; `name` is the signal
name from the channel map. Rates remain electronics hit rates, not particle counts or detector efficiencies.
