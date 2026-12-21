# How the DAQ works

This page explains how the E88 DAQ moves data from the boards to the files, and how a run is controlled.
It is an overview; each part links to the document with the details.

Words in *italics* are explained in the [glossary](glossary.md).

[Back to the README](../README.md)


## 1. A streaming DAQ

Many DAQ systems read the detectors only when a trigger fires.
The E88 DAQ is a *streaming* DAQ instead: the boards send every signal they record, all the time.

To make the data manageable, time is cut into short slices called *heartbeat frames* (about 0.52 ms each).
All boards cut their data at the same moments, so the slices of different boards can be put together afterwards.

Trigger signals still exist.
They are recorded as ordinary channels of an HR-TDC board, so the analysis can use them, but they do not decide what is written.


## 2. The boards

| Board | Role |
|---|---|
| MIKUMARI root (AMANEQ) | Sends the common clock and the heartbeat timing to the other AMANEQ boards. Sends no data. |
| HR-TDC (AMANEQ) | Records the time of the detector signals. Each board has 64 channels on two *mezzanines*. |
| Trigger receiver (AMANEQ) | Reads the trigger information of the E16 DAQ (*B2TT*) and writes it into the E88 data. |
| Radiation monitor (AMANEQ) | Reports radiation-induced errors. |
| HUL trigger, HUL matrix trigger | Make trigger signals from detector signals. |

All boards except the MIKUMARI root are *data sources*: each sends its data to the DAQ host over its own TCP connection (*SiTCP*).

The boards are set and read with *RBCP* through the tools in [amaneq/](../amaneq/README.md) and [hul/](../hul/README.md).


## 3. The data path

The DAQ is a chain of *NestDAQ* *devices*, one process each:

```
board ──► AmQStrTdcSampler ──► STFBuilder ──┐
board ──► AmQStrTdcSampler ──► STFBuilder ──┤
  ...           (one pair per data source)  ├──► TimeFrameBuilder ──► FileSink ──► runNNNNNN.dat
board ──► AmQStrTdcSampler ──► STFBuilder ──┘          │
                                                       │ side output (copies)
                                                       ├──► online filter ──► runNNNNNN_<kind>.dat
                                                       └──► live monitor (histograms in a web browser)
```

1. The **sampler** reads the data stream of one board.

2. The **STFBuilder** cuts it into *sub time frames*, one per heartbeat frame.

3. The **TimeFrameBuilder** collects the sub time frames of all data sources that belong to the same heartbeat frame and joins them into one *time frame*.

4. The **FileSink** writes the time frames to the run file.

5. The **side output** sends copies of time frames to the *online filters* and the *live monitor*.
   When they cannot keep up, they receive fewer copies; the main file is not affected.

How to build and start the chain: [nestdaq/README.md](../nestdaq/README.md).
The filters: [online-filter/README.md](https://github.com/jparc-saphire/nestdaq-filter/blob/7200d4e0514fee9048345c15dfd966461b5f5e8b/README.md).


## 4. Recording modes

A session uses one of these modes:

- **Full recording**: the main run file plus the files of one online filter.

- **Filter only**: only the files of the online filter, which keeps a selected part of the data.

- **No data files**: nothing is written; the session is used for the live monitor and checks.

The mode is chosen on the session page before the session starts.


## 5. Control of a run

```
session page ──► daqctl.py run ──► chain of devices (with its own Redis)
                                        ▲
controller page (RUN, STOP, END) ───────┘
```

1. **Prepare the boards.**
   `run-control/daqctl.py status` checks every board in the *setup file*.
   `daqctl.py prepare` initializes the HR-TDC boards that are not ready.

2. **Start a session.**
   The *session page* runs `daqctl.py run`, which checks the boards again and starts the chain.

3. **Take runs.**
   On the controller page, RUN starts a run and STOP ends it.
   At RUN the *heartbeat state* of the MIKUMARI root is switched on, so the boards start sending data; at STOP it is switched off again.
   A session can hold many runs.

4. **End the session.**
   END stops all devices.

Every step leaves a record: the result and every command in `report.json`, and one *run list* entry per run.

The details, including what to do when something goes wrong: [run-control/README.md](../run-control/README.md).


## 6. What a run leaves behind

| File | Contents |
|---|---|
| `runNNNNNN.dat` | All time frames of the run (full recording only) |
| `runNNNNNN_<kind>.dat` | The time frames kept by the online filter `<kind>` (for example `ps` for the plain prescale) |
| `runNNNNNN_<kind>.summary.json` | The filter settings and counts |
| `runNNNNNN_<kind>.marks.tsv` | Which time frames the filter kept, and why |
| `runlist/runNNNNNN.yaml` | The run list entry: times, release, board status, trigger and filter settings |

With several filter workers, each worker `k` writes its own set of these files, named `runNNNNNN_<kind>-w<k>.*`.

How to check these files: [tools/README.md](../tools/README.md) and the [quick start](quick-start.md).


## 7. Versions

The DAQ hosts run only tagged *releases* of this repository.
A run refuses to start from a checkout that is not a clean tag, and the run list records the tag of every run.

Software from other repositories (NestDAQ, firmware tools, the online analyzer) is pinned in `manifests/upstream.yaml` or as a submodule.
So the tag of a run identifies all the software it used.

How releases are made and installed: [tools/README.md](../tools/README.md#releases).
