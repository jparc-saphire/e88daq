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
- `0002-filesink-stop-drain.patch` (FileSink):
  - With `--multipart true` a FileSink without a DQM channel no longer throws on the first message: the number of DQM
    sub-channels is taken only when the channel exists.
  - At STOP, `PostRun` receives everything still queued on the input, until a receive times out (`--mq-timeout`, at most
    60 s), and with `--discard false` writes it to the run's file before the trailer. Before, it received at most ten
    messages, with a 200 ms pause before each, and dropped them whatever `--discard` said; the rest stayed in the queue,
    and since the devices stay up between the runs of a session, the next RUN wrote it at the start of the next run's
    file. The number of messages and bytes drained and written is logged.
- `0003-live-monitor.patch` (TimeFrameBuilder) samples built frames before output or discard, independently
  of the filter. The monitor channel uses a single zero-timeout send per sampled frame. Counters restart at RUN.
