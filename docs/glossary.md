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

**Base FPGA**

The FPGA of an AMANEQ board itself, as opposed to the FPGAs on its mezzanines.

**Beamtime**

A period in which the accelerator delivers beam to the experiment.

**Board-access lock**

A shared lock file that keeps two tools from reading or writing the boards at the same time.
The run control and the scaler monitor both take it.

**Coincidence**

Signals of two or more detectors within a short time window, taken as coming from the same particle.

**Controller page**

The web page of a running session, with the RUN, STOP and END buttons.
It is the NestDAQ web controller (`daq-webctl`) with E88 additions.

**DAQ**

Data acquisition: reading the detector signals and writing them to files.

**DAQ host**

A server that runs the DAQ processes and is connected to the boards by its own network.

**daq-webctl**

The NestDAQ web controller program behind the controller page.

**Data source**

A board whose data the DAQ reads: the trigger receiver, an HR-TDC board or the radiation monitor.
The data sources are listed under `data_sources` in the setup file.

**Device**

One process of a NestDAQ chain, for example a sampler, an STFBuilder or the FileSink.
NestDAQ starts, configures and stops the devices together.

**DQM**

Data-quality monitoring.
In the chain, `dqm` is the name of the side output of the TimeFrameBuilder.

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

**Flash**

The memory on a board that keeps the firmware while the power is off.
The FPGAs load their program from it at power-up or on request.

**FPGA**

Field-programmable gate array: the programmable chip on the boards.
Its program is called the firmware.


## G–N

**Grafana**

A web tool that draws the data collected by Prometheus as dashboards.

**HBF**

See *heartbeat frame*.

**Heartbeat delimiter**

The data word with which a board marks the end of a heartbeat frame.

**Heartbeat frame**

A fixed slice of time of 524,288 ns (about 0.52 ms).
All boards cut their data into heartbeat frames at the same moments, because MIKUMARI gives them the same clock.
A board marks the end of every heartbeat frame with a heartbeat delimiter in its data.

**Heartbeat state (HBF state)**

A switch on the MIKUMARI root.
When it is on, the boards send data cut into heartbeat frames; when it is off, they send nothing.
The DAQ switches it on at the start of a run and off at the end.

**HR-TDC**

High-resolution time-to-digital converter.
Here it means the AMANEQ board with the Str-HRTDC firmware, which records the time of every detector signal.
Each HR-TDC board carries two mezzanine cards ("up" and "low") with 32 channels each.

**HUL**

Hadron Universal Logic module: an FPGA board used for the trigger logic.
E88 uses one HUL for the trigger and one for the matrix trigger.

**Install prefix**

The directory into which NestDAQ and the devices are installed, given by the variable `NESTDDAQ_PREFIX`.

**J-PARC**

Japan Proton Accelerator Research Complex, the accelerator facility where E88 runs.

**JSROOT**

The JavaScript viewer of ROOT histograms, used by the live monitor in the web browser.

**JTAG**

The programming and debugging port of an FPGA.

**Leading edge, trailing edge**

The times at which a signal crosses the threshold going up (leading) and going down (trailing).
Their difference is the *time over threshold*.

**Live monitor**

The online analyzer: a program that fills histograms from the data during a run and shows them in a web browser.
Its source is in a separate repository and is pinned in `online-analyzer/`.

**Matrix trigger**

A trigger made by a HUL that accepts only chosen combinations of detector segments.
The combinations are loaded as a table.

**Metric**

A named number, such as a rate or a counter, that a program publishes for monitoring.

**Mezzanine**

A small board mounted on another board.
On an HR-TDC board, the two mezzanines hold the TDC channels.

**MIKUMARI**

The link that connects the AMANEQ boards to one board, the MIKUMARI root.
The root sends the common clock and the heartbeat timing over it, so that all boards are synchronized.

**MRPC**

Multi-gap resistive plate chamber: a detector of E88 used for time-of-flight measurement.

**Multipart message**

One FairMQ message made of several parts.
The FileSinks receive one time frame as one multipart message.

**NestDAQ**

The DAQ framework used here, developed by the SPADI Alliance.
It runs the devices, connects them with FairMQ and keeps their settings and state in Redis.

**nestdaq-user-impl**

The NestDAQ repository with the standard devices (sampler, STFBuilder, TimeFrameBuilder, FileSink).
e88daq builds a copy of it with its own patches.

**NIM**

A standard for logic signals and modules in nuclear and particle physics electronics.
The front-panel logic signals of the HUL are NIM signals.


## O–R

**Online filter**

A NestDAQ device that reads a copy of the time frames during a run (the side output) and keeps only some of them in a separate file.
For example, a prescale filter keeps one time frame in N, and a coincidence filter keeps time frames in which chosen detectors fired together.
See [online-filter/README.md](https://github.com/jparc-saphire/nestdaq-filter/blob/7200d4e0514fee9048345c15dfd966461b5f5e8b/README.md).

**Power cycle**

Switching a board off and on again, which reloads all its FPGAs from flash.

**Prescale**

Keeping only one of every N items, to reduce the amount of data.
"Unbiased" means the choice does not depend on the content.

**Prometheus**

A monitoring server that collects metrics from programs over HTTP and keeps them as time series.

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

**Replay**

Feeding data saved from real boards into the DAQ chain instead of reading the boards.
It is used for tests without hardware.

**ROOT**

The data analysis framework of CERN, used for histograms and analysis files.

**Run**

One period of data taking with one run number, from RUN to STOP.
Its data are written to `runNNNNNN.dat`, where `NNNNNN` is the run number with six digits.

**Run comment**

A short text set for each run, at most 255 bytes.
The FileSink writes it into the header and the trailer of the run file.

**Run list**

The record of all runs: one YAML file per run in the `runlist/` directory next to the data, with the time, the settings and the board status.

**Run mark**

The file `.daq-active` in the data directory, present while a run is being taken.
Tools that must not disturb a run check for it.


## S–Z

**SC**

The scintillation counters of E88.
Several online filters look for coincidences of SC hits.

**Scaler**

A counter on a board that counts signals, for example the hits of each channel.

**SEM**

The function in the FPGA firmware that finds and corrects errors that radiation causes in the configuration memory of the FPGA (see *SEU*).

**Session**

One start of the DAQ chain, from starting the devices to ending them.
A session can hold many runs.

**Session page**

A web page that starts a session, shows the last result, and offers the board preparation.
See [run-control/README.md](../run-control/README.md).

**Setup file**

`config/local/setup.yaml`: the list of boards, their addresses and the storage directory for one DAQ configuration.
The template is `config/setup.yaml.example`.

**SEU**

Single-event upset: a bit of memory flipped by radiation.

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

**Str-HRTDC**

The firmware that makes an AMANEQ board a streaming HR-TDC.

**Submodule**

Another Git repository included in this one at a fixed commit, for example `online-analyzer/`.
`git clone --recurse-submodules` fetches them together with this repository if you have access to all of them. The [quick start](quick-start.md) shows how to fetch only the public dependencies.

**TDC**

Time-to-digital converter: a circuit that records the time of a signal.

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

**UNBOUND**

The value written in a record when the value is not known or was not recorded.

**Worker**

One copy of an online filter.
Several workers can run side by side, each with its own output files.
