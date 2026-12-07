# Patches to nestdaq-user-impl

`nestdaq/scripts/prepare-user-impl-build-copy.sh` applies every `*.patch` here, in name order, to the build copy of the
pinned commit (`../../../manifests/upstream.yaml`); a patch that does not apply exactly stops the build copy. The upstream
checkout itself is not modified.

- `0001-timeframebuilder-recovery.patch` (TimeFrameBuilder):
  - The metric written once a second (`SuccessfulRatio`) uses a millisecond timestamp, and a failed write is logged and
    ignored. With a timestamp in seconds, two writes within the same second were rejected by the time series
    (`DUPLICATE_POLICY block`); the exception was not caught and the TimeFrameBuilder stopped.
  - A received sub time frame checks only its own time frame for completeness, and the timeout and depth-limit handling
    walks the time frames in the order they first arrived, oldest first, instead of scanning the whole buffer for every
    sub time frame. When the sources fell out of step by more than the buffer timeout (after a stop downstream), the
    buffer filled with incomplete time frames, the scan made the building slower than the incoming data, and it never
    caught up.
