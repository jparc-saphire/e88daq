# HUL trigger parameter files

This page lists the parameter files in `hul/trigger/param/` and what each one sets.

[Back to hul/trigger](../README.md)

If a word on this page is new to you, look it up in the [glossary](../../../docs/glossary.md).

NIM is the standard of the logic signals on the front panel; the board has four NIM outputs, NIM OUT 1 to 4.

The files in `param/` are of two kinds.

- Register settings, written with `write register`.
- NIM output settings, written with `write nimio`.

Inside the register files, the trigger logic is divided into regions, as the headers of the files say:

- Region 1: TOF (time of flight) segment selection.
- Region 2A to 2F: beam and scattering ("scat") coincidences.
- Region 3: trigger OR and prescaler.
- Region 4: clock and reserve.

A *gate* setting decides when a region passes signals: 0 off, 1 in the spill, 2 outside the spill, 3 both (OR).
A spill gate is a gate that is open only in the spill.

BH2 and BAC are names of firmware inputs.
In E88, BH2 carries the SC OR and BAC the MRPC OR, as the comments in `param/nimio.txt` say.
An OR is a signal that fires when any of its channels fires.
Mtx2D-1 is an input from the matrix trigger.
The other signal names, such as Clock PS and Level1 OR, are those of the firmware; see the comments in the reference files of the submodule.

### Register settings

| File | Content |
|---|---|
| `scor.txt` | the base file |
| `scor-clock10k.txt` | `scor.txt` plus the 10 kHz clock on Clock PS, gate always open |
| `clock1k.txt` | the 1 kHz clock |
| `clock.txt` | `clock1k.txt` with the 10 kHz clock also selected, and the gates of Region 3 and 4 set to 3 |
| `scor-mrpcor.txt` | `scor.txt` with BAC OR in the beam coincidence, and the gates of Region 3 and 4 set to 3 |
| `scor-mtx.txt` | `scor-mrpcor.txt` with Mtx2D-1 in the Region 2A scat coincidence |

With the gates of Region 3 and 4 set to 3, `scor-mrpcor.txt` passes without spill gates.

### NIM output settings

| File | NIM OUT 1 | NIM OUT 2 | NIM OUT 3 | NIM OUT 4 |
|---|---|---|---|---|
| `nimio.txt` | BH2 OR | BH2 OR | BAC OR | Beam of Region 2A |
| `nimio-clock10k.txt` | 10 kHz clock | 10 kHz clock | | |
| `nimio-clock1k.txt` | 1 kHz clock | 1 kHz clock | | |
| `nimio-clock.txt` | BH2 OR of Region 2A | BAC OR of Region 2A | 141 (no signal) | Level1 OR |

In `nimio-clock.txt`, NIM OUT 3 is 141, which selects no signal, so the firmware outputs 0.
