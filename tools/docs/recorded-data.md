# Check recorded data

This page describes the tools that check the files written by the DAQ.

[Back to the tools README](../README.md)

If a word on this page is new to you, look it up in the [glossary](../../docs/glossary.md).


## Before you start

These tools read the files that the DAQ wrote.
They need no board and no running DAQ.

Most of them read a FileSink file: a run file as written by the FileSink device.
"TF" means time frame, and "STF" means sub time frame (the data of one board for one time frame).

The labels **Read only** and **New files** are explained in the [tools README](../README.md#what-the-labels-mean).

## Count the time frames in a run file

`compare_recorded_tf.py` answers: does every time frame in the file hold data from every board? **Read only.**

```bash
python3 tools/compare_recorded_tf.py <file> > check.json
```

It reads the TF and STF headers of one or more FileSink files.
It counts the coverage per source and per FEM (front-end module, one board), and the HR-TDC heartbeat delimiters.
With `--b2tt` it also counts the B2TT records of the trigger receiver per second.

How to read the main numbers: step 5 of the [quick start](../../docs/quick-start.md#5-check-the-time-frames-in-a-file).

## Count the words per channel

`decode_amq_strtdc.py` answers: how many words of each kind did each channel of an AMANEQ board send? **Read only.**

```bash
python3 tools/decode_amq_strtdc.py <file> --format filesink
```

It counts the AMANEQ StrTdc words per channel: data, heartbeat delimiters, trailers, and throttling.
StrTdc is the data format of the streaming TDC (time-to-digital converter) firmware of the AMANEQ boards.

The input is a FileSink file.
With `--format raw` it is a raw SiTCP capture instead: the TCP stream of one board, saved as it arrived.
`--json <summary.json>` also writes the summary to a file.

## Compare the heartbeat frames of two files

`compare_hbframes.py` answers: did two boards deliver the same heartbeat frames? **Read only.**

```bash
python3 tools/compare_hbframes.py <file-a> <file-b>
```

It compares the heartbeat-frame numbers of two captures.
It reports frames that are missing, duplicated, or offset.

## Check and split a time-frame file by board

`demux_timeframe.py` answers: is every time frame of a TimeFrameBuilder output complete? **New files.**

```bash
python3 tools/demux_timeframe.py <file> --out <new-dir>
```

It checks that each TF holds every FEM of the setup once, that the IDs match, that there are no duplicates, and that the file ends with the FileSink trailer.
It writes the unchanged STF stream of each source to `<new-dir>/<role>.stf`.
`<role>` is the name of the data source in the setup file (by default `config/local/setup.yaml`; another one with `--manifest <file>`).
