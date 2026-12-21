# SEM monitor

This page explains the optional monitor of the single-event upset mitigation (SEM) state of the FPGAs.

[Back to the AMANEQ README](../README.md)

- The optional `sem` configuration adds the SEM (single-event upset mitigation) state of the base FPGA and the
  mezzanines, read by `monitor/sem_monitor.py` (pure Python, no vendor library) inside the scaler cycle, under the
  same lock, every `every_cycles` cycles. Per FPGA it reads the SDS status byte (bit 4: SEM watchdog alarm, bit 5:
  uncorrectable error, sticky) and the 16-bit correction count. The count is read byte by byte, so it is read twice
  (three times when the two differ) and a value is taken only when two readings agree. Exported as
  `e88_amaneq_sem_corrections_total{board,fpga}` (corrections since the collector started),
  `..._correction_count` (the register: corrections since the FPGA was last configured or reset),
  `..._count_clears_total` (times the register fell back to a lower value, i.e. the FPGA was reconfigured or reset;
  a fall from 2^15 or more is taken as a wrap past 2^16 instead), `..._alarm{alarm=watchdog|uncorrectable}`,
  `..._read_ok`, `..._sample_age_seconds`,
  `..._board_stopped{board}`, `..._targets` (the number of FPGAs configured) and
  `..._target_info{board,fpga,role,kind}` (role `hrtdc`, `receiver` or `root`); raw readings go to daily
  `amaneq-sem-*.jsonl` files, with the local time and its offset, the role of each board and, per FPGA, the seconds
  since its previous good sample (a change of the count happened within that interval, not at the reading). A raised alarm is also printed
  on standard error. Nothing is done to the board: an uncorrectable error needs a reconfiguration (`../run-control/daqctl.py reconfig`), which is an
  operator decision.
- `sem.base_only` adds the base FPGA of boards without mezzanines: the B2TT receiver (role `receiver`) and the
  MIKUMARI primary (role `root`). Each entry names a board of the manifest's `operational_control` with that role
  and gives `expected_identity`, which must equal the manifest's `identity_value` for it. The identity register is
  fixed by the role: the receiver's build-flavor word `0x31600000` (its BCT version is shared with other images) and
  the root's BCT version `0xE0100000`. The receiver is reached at its data-source endpoint and the root at
  `timing_root`. Only these identity registers and the SDS registers (status `0xC0000000`, count `0xC1000000` and
  `0xC1010000`) can be read; no write, bus-bridge transaction or scaler read can be sent to these boards. A stop of
  one of them also stops board health for it, and the other boards go on. The SEM metrics carry `board=receiver`
  or `board=root` with `fpga=base`.

- The SEM reader is stricter than the scaler reader, because a mezzanine that does not answer a bus-bridge request
  blocks the RBCP of the whole board until a power cycle. It checks every address against a fixed allow list before
  sending (the bus-bridge write command cannot be built; the only writes are the base FPGA's bridge transmit and
  execute registers), sends one byte per transaction, and never resends. Before the first SEM read it checks the
  base and mezzanine firmware versions (BCT `0xE010`, 32 bits) against `expected_base_version` and
  `expected_mezzanine_version` (one value or a list of accepted values). A timeout, bus error, malformed reply or version mismatch stops the board: the
  collector does not access it again, and writes `<archive_dir>/sem-stopped/<board>.json` with the reason and the
  last packet, so that a restarted collector keeps away from it too. Remove that file after checking the board to
  resume, then restart the collector. While a board is stopped, the scaler and board-health readers skip it too
  (`board_stopped`).
