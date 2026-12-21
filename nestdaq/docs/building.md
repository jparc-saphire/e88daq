# Build NestDAQ in detail

This page lists the commands that build NestDAQ, nestdaq-user-impl and the E88 devices on one host, and the patches applied on the way.

[Back to the nestdaq README](../README.md)

## Build NestDAQ (once per host)

Upstream sources are not modified. Their commits are pinned in `../manifests/upstream.yaml`;
sources, build trees, and the install prefix live outside this repository.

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

## Patches applied to the build copy

The build copy of nestdaq-user-impl gets the source patches of `patches/nestdaq-user-impl/` (see the README there); a patch that does not
apply exactly to the pinned commit stops the script. One patch makes the TimeFrameBuilder survive a rejected metric write and
recover after its sources fell out of step; another makes the FileSink accept multipart input without a DQM channel and write what is still queued at STOP to the run's file.
