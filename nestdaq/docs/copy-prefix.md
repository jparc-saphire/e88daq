# Copy a built prefix to another host

This page explains how to reuse a NestDAQ installation built on one host on another host.

[Back to the nestdaq README](../README.md)

## Copy the prefix

A prefix built once can be copied to the local disk of another host with the same OS and compiler, instead of building it again there:

```bash
nestdaq/scripts/copy-prefix.sh <source-prefix> <new-prefix>     # <new-prefix> must not exist
```

## What the script does

The installed programs search for libraries in `$ORIGIN/../lib64` first and then in the absolute path of the source prefix, and the Boost
libraries are in `lib/`, which `$ORIGIN/../lib64` does not cover. A plain `cp -a` would therefore keep loading Boost from the source prefix.
The script adds a symlink in `lib64/` for every library of `lib/` that `lib64/` lacks, rewrites the source path in text files, checks every program
of `bin/` and library of `lib64/` with `ldd` (the launchers put `<prefix>/lib64:<prefix>/lib` in `LD_LIBRARY_PATH`, which a few programs need), and writes
`SHA256SUMS` and `COPY-MANIFEST.json` in the new prefix. Programs that need ROOT (`TriggerView`) are reported and are not used by the chains.
Start the copy through the launchers with `--prefix <new-prefix>`; build the devices and the online filter against the copy
(`NESTDDAQ_PREFIX=<new-prefix> nestdaq/scripts/build-devices.sh`, `cmake -DCMAKE_PREFIX_PATH=<new-prefix> -DE88_FILTER_BUILD_DEVICES=ON`) so that their
search paths do not point to the source prefix either.
