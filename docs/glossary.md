# Glossary

This page explains the words and abbreviations used in the e88daq documents.
The entries are in alphabetical order.

[Back to the README](../README.md)


## A–F

**AMANEQ**

A front-end board developed by the SPADI Alliance for streaming DAQ systems.
E88 uses AMANEQ boards in four roles: MIKUMARI root, HR-TDC, trigger receiver and radiation monitor.

**AmQStrTdcSampler**

The NestDAQ device that reads the data stream of one AMANEQ board over SiTCP.
There is one per data source.

**B2TT**

The trigger and timing link of the E16 DAQ.
The trigger receiver board reads it and writes B2TT records into the E88 data.
Each record carries the E16 trigger information: spill ID, event ID and time stamp.
These records let the analysis match E88 data to E16 events.

**Beamtime**

A period in which the accelerator delivers beam to the experiment.

**Coincidence**

Signals of two or more detectors within a short time window, taken as coming from the same particle.

**Controller page**

The web page of a running session, with the RUN, STOP and END buttons.
It is the NestDAQ web controller (`daq-webctl`) with E88 additions.

**DAQ**

Data acquisition: reading the detector signals and writing them to files.

**DAQ host**

A server that runs the DAQ processes and is connected to the boards by its own network.

**Data source**

A board whose data the DAQ reads: the trigger receiver, an HR-TDC board or the radiation monitor.
The data sources are listed under `data_sources` in the setup file.

**Device**

One process of a NestDAQ chain, for example a sampler, an STFBuilder or the FileSink.
NestDAQ starts, configures and stops the devices together.

**E16, E88**

Two experiments at J-PARC that run on the same beamline.
E88 takes its own data with this DAQ and also records the E16 trigger information (see B2TT).

**FairMQ**

The message-passing library that NestDAQ devices use to send data to each other.

**FEM**

Front-end module: a board that digitizes detector signals and sends the data, here an AMANEQ board.
Every FEM has an ID, written in the header of each of its sub time frames.

**FileSink**

The NestDAQ device that writes time frames to a run file.

**Filter**

See *online filter*.

**FPGA**

Field-programmable gate array: the programmable chip on the boards.
Its program is called the firmware.


## H–N

**HBF**

See *heartbeat frame*.

**Heartbeat frame**

A fixed slice of time of 524,288 ns (about 0.52 ms).
All boards cut their data into heartbeat frames at the same moments, because MIKUMARI gives them the same clock.
A board marks the end of every heartbeat frame with a heartbeat delimiter in its data.

**Heartbeat state (HBF state)**

A switch on the MIKUMARI root.
When it is on, the boards send data cut into heartbeat frames; when it is off, they send nothing.
The DAQ switches it on at the start of a run and off at the end.

**Heartbeat delimiter**

The data word with which a board marks the end of a heartbeat frame.

**HR-TDC**

High-resolution time-to-digital converter.
Here it means the AMANEQ board with the Str-HRTDC firmware, which records the time of every detector signal.
Each HR-TDC board carries two mezzanine cards ("up" and "low") with 32 channels each.

**HUL**

Hadron Universal Logic module: an FPGA board used for the trigger logic.
E88 uses one HUL for the trigger and one for the matrix trigger.

**J-PARC**

Japan Proton Accelerator Research Complex, the accelerator facility where E88 runs.

**Leading edge, trailing edge**

The times at which a signal crosses the threshold going up (leading) and going down (trailing).
Their difference is the *time over threshold*.

**Live monitor**

The online analyzer: a program that fills histograms from the data during a run and shows them in a web browser.
Its source is in a separate repository and is pinned in `online-analyzer/`.

**Matrix trigger**

A trigger made by a HUL that accepts only chosen combinations of detector segments.
The combinations are loaded as a table.

**Mezzanine**

A small board mounted on another board.
On an HR-TDC board, the two mezzanines hold the TDC channels.

**MIKUMARI**

The link that connects the AMANEQ boards to one board, the MIKUMARI root.
The root sends the common clock and the heartbeat timing over it, so that all boards are synchronized.

**MRPC**

Multi-gap resistive plate chamber: a detector of E88 used for time-of-flight measurement.

**NestDAQ**

The DAQ framework used here, developed by the SPADI Alliance.
It runs the devices, connects them with FairMQ and keeps their settings and state in Redis.


## O–R

**Online filter**

A NestDAQ device that reads a copy of the time frames during a run (the side output) and keeps only some of them in a separate file.
For example, a prescale filter keeps one time frame in N, and a coincidence filter keeps time frames in which chosen detectors fired together.
See [online-filter/README.md](../online-filter/README.md).

**Prescale**

Keeping only one of every N items, to reduce the amount of data.
"Unbiased" means the choice does not depend on the content.

**Radiation monitor**

An AMANEQ board that reports radiation-induced errors in the FPGAs.
It is read as a data source like the others.

**RBCP**

Remote Bus Control Protocol: the part of SiTCP that reads and writes board registers over UDP.
All board settings are made with it.

**Redis**

A small database server.
NestDAQ keeps the settings and state of its devices there.
Every DAQ session starts its own Redis on the local host.

**Register**

A setting or a counter inside a board, read or written with RBCP.

**Release**

A version of this repository marked with a Git tag such as `v1.1.26`.
The DAQ hosts run only releases, and each run records its release.

**Run**

One period of data taking with one run number, from RUN to STOP.
Its data are written to `runNNNNNN.dat`, where `NNNNNN` is the run number with six digits.

**Run list**

The record of all runs: one YAML file per run in the `runlist/` directory next to the data, with the time, the settings and the board status.


## S–Z

**SC**

The scintillation counters of E88.
Several online filters look for coincidences of SC hits.

**Session**

One start of the DAQ chain, from starting the devices to ending them.
A session can hold many runs.

**Session page**

A web page that starts a session, shows the last result, and offers the board preparation.
See [run-control/README.md](../run-control/README.md).

**Setup file**

`config/local/setup.yaml`: the list of boards, their addresses and the storage directory for one DAQ configuration.
The template is `config/setup.yaml.example`.

**Side output**

A second output of the TimeFrameBuilder that sends copies of time frames to the online filters and the live monitor.
It never slows down the main output.

**SiTCP**

A TCP/IP implementation inside the FPGA.
The boards send their data over SiTCP TCP and are controlled with RBCP.

**Spill**

The period, a few seconds long, in which the accelerator extracts beam.
Spills repeat every few seconds.

**STF (sub time frame)**

The data of one data source for one time frame.

**STFBuilder**

The NestDAQ device that cuts the data of one board into sub time frames.

**Submodule**

Another Git repository included in this one at a fixed commit, for example `online-analyzer/`.
`git clone --recurse-submodules` fetches them together with this repository.

**Throttling**

A board that cannot send all its data in time drops some of it and sets a throttling flag in its data.

**Time frame (TF)**

The data of all data sources for the same heartbeat frame, put together.
Here one time frame holds one heartbeat frame.

**Time over threshold (ToT)**

The time between the leading and the trailing edge of a signal.
It grows with the size of the signal.

**TimeFrameBuilder (TFB)**

The NestDAQ device that collects the sub time frames of all data sources with the same heartbeat-frame number and joins them into one time frame.

**Trigger**

A signal that tells that an interesting event may have happened.
In this streaming DAQ the trigger signals are recorded like other signals and do not decide what is written.

**Trigger receiver**

The AMANEQ board that reads the B2TT link of E16 and puts B2TT records into the E88 data.
In the setup file it has the role `receiver`.

**Worker**

One copy of an online filter.
Several workers can run side by side, each with its own output files.
