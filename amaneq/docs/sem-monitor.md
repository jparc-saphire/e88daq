# SEM monitor

This page explains the optional part of the [scaler monitor](scaler-monitor.md) that reads the SEM state of the FPGAs.
Radiation can flip bits in the configuration memory of an FPGA; this is a single-event upset (SEU).
SEM (single-event upset mitigation) is the logic in the firmware that detects and corrects such upsets.

[Back to the AMANEQ README](../README.md).
For words such as *FPGA*, *mezzanine*, *RBCP* or *trigger receiver*, see the [glossary](../../docs/glossary.md).


## What it reads

The optional `sem` configuration adds the SEM state of the base FPGA and the mezzanines.
The base FPGA is the main FPGA of an AMANEQ board, as opposed to the FPGAs on its mezzanines.

The state is read by `monitor/sem_monitor.py` (pure Python, no vendor library).
It is read inside the scaler cycle, under the same lock, every `every_cycles` cycles.

Per FPGA it reads two values from the SDS registers, the SEM status registers:

- the SDS status byte: bit 4 is the SEM watchdog alarm, bit 5 is the uncorrectable error (sticky, that is, it stays set);
- the 16-bit correction count.

The count is read byte by byte.
So it is read twice (three times when the two differ), and a value is taken only when two readings agree.


## Metrics

| Metric | Meaning |
|---|---|
| `e88_amaneq_sem_corrections_total{board,fpga}` | corrections since the collector started |
| `e88_amaneq_sem_correction_count` | the register: corrections since the FPGA was last configured or reset |
| `e88_amaneq_sem_count_clears_total` | times the register fell back to a lower value |
| `e88_amaneq_sem_alarm{alarm=watchdog\|uncorrectable}` | the two alarm bits |
| `e88_amaneq_sem_read_ok` | the last read succeeded |
| `e88_amaneq_sem_sample_age_seconds` | age of the last good sample |
| `e88_amaneq_sem_board_stopped{board}` | the reader has stopped the board (see below) |
| `e88_amaneq_sem_targets` | the number of FPGAs configured |
| `e88_amaneq_sem_target_info{board,fpga,role,kind}` | role `hrtdc`, `receiver` or `root` |

A fall of the register to a lower value means that the FPGA was reconfigured or reset.
A fall from 2^15 or more is taken as a wrap past 2^16 instead.


## Raw readings and alarms

Raw readings go to daily `amaneq-sem-*.jsonl` files.
Each record has the local time and its offset, and the role of each board.

Per FPGA, a record also has the seconds since its previous good sample.
A change of the count happened within that interval, not at the reading.

A raised alarm is also printed on standard error.

Nothing is done to the board.
An uncorrectable error needs a reconfiguration (`run-control/daqctl.py reconfig` from the top of the repository), which is an operator decision.
See [run-control/README.md](../../run-control/README.md).
To post the alarm to a chat channel, see [Discord alerts](discord-alerts.md).


## Boards without mezzanines

`sem.base_only` adds the base FPGA of boards without mezzanines:

- the B2TT receiver (role `receiver`);
- the MIKUMARI primary (role `root`), the board that sends the common clock.

Each entry names a board of the manifest's `operational_control` with that role.
It gives `expected_identity`, which must equal the manifest's `identity_value` for it.

The identity register is fixed by the role:

- the receiver: the build-flavor word `0x31600000` (its BCT version is shared with other images);
- the root: the BCT version `0xE0100000`.

The receiver is reached at its data-source endpoint and the root at `timing_root`.

Only these identity registers and the SDS registers (status `0xC0000000`, count `0xC1000000` and `0xC1010000`) can be read.
No write, bus-bridge transaction or scaler read can be sent to these boards.

A stop of one of them also stops board health for it, and the other boards go on.
The SEM metrics carry `board=receiver` or `board=root` with `fpga=base`.


## Why the SEM reader is strict

The SEM reader is stricter than the scaler reader.
A mezzanine that does not answer a bus-bridge request blocks the RBCP of the whole board until a power cycle (switching the board off and on).
The bus bridge is the path through which the base FPGA reaches the mezzanines.

So the reader:

- checks every address against a fixed allow list before sending;
- cannot build the bus-bridge write command; the only writes are the base FPGA's bridge transmit and execute registers;
- sends one byte per transaction, and never resends.

Before the first SEM read it checks the base and mezzanine firmware versions (BCT `0xE010`, 32 bits).
It compares them with `expected_base_version` and `expected_mezzanine_version` (one value or a list of accepted values).


## When a board is stopped

A timeout, bus error, malformed reply or version mismatch stops the board.
The collector does not access it again.

It writes `<archive_dir>/sem-stopped/<board>.json` with the reason and the last packet.
So a restarted collector keeps away from the board too.

To resume, check the board, remove that file, then restart the collector.

While a board is stopped, the scaler and board-health readers skip it too (`board_stopped`).
