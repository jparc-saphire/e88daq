# Detector names from runtime parameters

This page explains how the [scaler monitor](scaler-monitor.md) labels board channels with detector names, using the channel map of the experiment.

[Back to the AMANEQ README](../README.md).
For words such as *mezzanine*, *DAQ* or *run*, see the [glossary](../../docs/glossary.md).


## Turn it on

The channel map tells which detector signal is cabled to which board channel.
It is kept in private parameter files, outside this repository.
The parameter index is the file that lists the parameter files and the runs they apply to.

Set these keys in the collector settings to use the parameter index and channel-map v1 format:

- `param_index`: the parameter index file;
- `param_run`: the reference run;
- `slot_channel_offsets`: explicit offsets of the two mezzanine slots (board channel = local scaler channel + slot offset).

The run is a reference for selecting the wiring version.
It does not track the current DAQ run automatically.

Verify which physical mezzanine supplies board channels 0..31 and 32..63.


## How the files are used

The private parameter files stay outside this repository.
They are read at startup.
Their hashes, the chosen run and the slot offsets are recorded with the raw snapshots.

Restart to change the map.


## Use the names in Grafana

Grafana is the web tool that draws the metrics collected by Prometheus as dashboards; see the [scaler monitor](scaler-monitor.md#what-it-does).

`e88_amaneq_channel_info{board,slot,ch,mapped,detector,module,layer,segment,side,name,plane}` is a mapping gauge.
A gauge is a Prometheus metric that holds a current value; this one carries the names in its labels.

Join it to the existing raw channel-rate series in Grafana.
This preserves the board view and avoids confusing unmapped inputs with zero-rate detector channels.

Plane names are detector/module/layer keys.
`name` is the signal name from the channel map.

Rates remain electronics hit rates, not particle counts or detector efficiencies.
