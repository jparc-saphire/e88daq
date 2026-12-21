# Build NestDAQ in detail

This page lists every command that builds NestDAQ and the E88 devices on one host.

It also explains the patches that are applied on the way.

[Back to the nestdaq README](../README.md)

If a word is new to you, look it up in the [glossary](../../docs/glossary.md).


## What gets built

Three pieces of software are built, in this order:

1. **NestDAQ**, the DAQ framework.

2. **nestdaq-user-impl**, the NestDAQ repository that holds the standard devices, such as the sampler, the STFBuilder, the TimeFrameBuilder and the FileSink.

3. **The E88 devices** in `nestdaq/devices/`.

All three are installed into one directory, the *install prefix* (`$NESTDDAQ_PREFIX`).
An install prefix is the directory that receives the `bin/`, `lib/` and `lib64/` directories of the installed programs.


## Where the sources live

The upstream sources are not modified.
Their commits are pinned in `manifests/upstream.yaml` (at the top of the repository).

The sources, the build trees and the install prefix live outside this repository.
Their paths are set in `config/local/nestdaq.env`.


## Build NestDAQ (once per host)

Run these commands from the top directory of the repository:

```bash
cp config/local.env.example config/local/nestdaq.env   # fill in the paths
set -a; . config/local/nestdaq.env; set +a
nestdaq/scripts/check-prerequisites.sh                  # read-only host survey
nestdaq/scripts/fetch-upstream.sh                       # prints the clone plan
NESTDAQ_FETCH_APPROVED=yes nestdaq/scripts/fetch-upstream.sh --execute
nestdaq/scripts/prepare-nestdaq-source-overlay.sh       # build copy with the Redis subscriber-shutdown and FairMQ link fixes
cmake -DCMAKE_PREFIX_PATH="$NESTDDAQ_PREFIX" -DCMAKE_INSTALL_PREFIX="$NESTDDAQ_PREFIX" \
  -B "$NESTDDAQ_BUILD" -S "$NESTDDAQ_SOURCE_OVERLAY"
cmake --build "$NESTDDAQ_BUILD" --parallel && cmake --install "$NESTDDAQ_BUILD"
nestdaq/scripts/prepare-user-impl-build-copy.sh         # build copy without RHTTP, linked through FairMQ::FairMQ, with patches/nestdaq-user-impl applied
cmake -DCMAKE_PREFIX_PATH="$NESTDDAQ_PREFIX;$NESTDDAQ_FETCH_DIR/uhbook" -DCMAKE_INSTALL_PREFIX="$NESTDDAQ_PREFIX" \
  -B "$NESTDDAQ_USER_IMPL_BUILD" -S "$NESTDDAQ_USER_IMPL_BUILD_COPY"
cmake --build "$NESTDDAQ_USER_IMPL_BUILD" --parallel && cmake --install "$NESTDDAQ_USER_IMPL_BUILD"
nestdaq/scripts/build-devices.sh                        # devices in nestdaq/devices (build/devices)
```

The path variables of `config/local/nestdaq.env` are really spelled `NESTDDAQ_...`, with two D's.
The approval variable `NESTDAQ_FETCH_APPROVED` has one D.

The steps do the following:

1. Copy the template of the host settings and fill in the paths in the copy.

2. Load the settings into the shell.

3. Survey the host. This step only reads and changes nothing.

4. Print the clone plan of the upstream sources. Nothing is cloned yet.

5. Clone them. The clone runs only with `NESTDAQ_FETCH_APPROVED=yes` and `--execute`.

6. Make a build copy of NestDAQ (the *source overlay*) with two fixes: one for the shutdown of the Redis subscriber and one for linking FairMQ.

7. Configure, build and install NestDAQ into the install prefix.

8. Make a build copy of nestdaq-user-impl.
   The copy is built without RHTTP (the web server of ROOT, the CERN data analysis framework), is linked through the CMake target `FairMQ::FairMQ`, and has the patches of `nestdaq/patches/nestdaq-user-impl/` applied.

9. Configure, build and install nestdaq-user-impl into the install prefix.

10. Build the devices of `nestdaq/devices/` into `build/devices`.


## Patches applied to nestdaq-user-impl

The build copy of nestdaq-user-impl gets the source patches of `nestdaq/patches/nestdaq-user-impl/`.
The [README there](../patches/nestdaq-user-impl/README.md) explains each patch.

A patch that does not apply exactly to the pinned commit stops the script.

The patches change two devices:

- One patch makes the TimeFrameBuilder survive a rejected metric write.
  It also makes the TimeFrameBuilder recover after its sources fell out of step.

- Another patch makes the FileSink accept multipart input without a DQM channel.
  A *multipart* message is one message made of several parts; a *DQM channel* is an extra output for data-quality monitoring.
  The same patch makes the FileSink write what is still queued at STOP to the run's file.

A third patch, `0003-live-monitor.patch`, adds the output of the TimeFrameBuilder that the live monitor reads.
