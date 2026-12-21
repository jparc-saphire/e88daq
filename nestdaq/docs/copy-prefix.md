# Copy a built prefix to another host

This page explains how to reuse a NestDAQ installation built on one host on another host, without building it again.

[Back to the nestdaq README](../README.md)

If a word is new to you, look it up in the [glossary](../../docs/glossary.md).


## Copy the prefix

The *install prefix* is the directory into which NestDAQ and its devices were installed (see [Build NestDAQ in detail](building.md)).

A prefix built once can be copied to the local disk of another host.
The other host must have the same operating system and the same compiler.

```bash
nestdaq/scripts/copy-prefix.sh <source-prefix> <new-prefix>     # <new-prefix> must not exist
```

Replace `<source-prefix>` with the existing install prefix and `<new-prefix>` with the new directory.
The new directory must not exist yet.


## Use the copy

Start the programs of the copy through the launchers with `--prefix <new-prefix>`.

Build the devices and the online filter against the copy, so that their library search paths do not point to the source prefix either:

- Devices: `NESTDDAQ_PREFIX=<new-prefix> nestdaq/scripts/build-devices.sh`

- Online filter: `cmake -DCMAKE_PREFIX_PATH=<new-prefix> -DE88_FILTER_BUILD_DEVICES=ON`


## Why a plain copy is not enough

The installed programs search for libraries in two places, in this order:

1. `$ORIGIN/../lib64`, that is, the `lib64/` directory next to the program's own `bin/` directory.

2. The absolute path of the source prefix.

The Boost libraries (a common collection of C++ libraries) are in `lib/`, which `$ORIGIN/../lib64` does not cover.
A plain `cp -a` would therefore keep loading Boost from the source prefix.


## What the script does

1. It adds a symbolic link in `lib64/` for every library of `lib/` that `lib64/` lacks.

2. It rewrites the source path in text files.

3. It checks every program of `bin/` and every library of `lib64/` with `ldd`, the tool that lists the libraries a program loads.
   The launchers put `<prefix>/lib64:<prefix>/lib` in `LD_LIBRARY_PATH` (the extra library search path), which a few programs need.

4. It writes `SHA256SUMS` and `COPY-MANIFEST.json` in the new prefix.

Programs that need ROOT (the CERN data analysis framework), such as `TriggerView`, are reported.
The chains do not use them.
