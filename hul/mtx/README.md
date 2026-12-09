# hul/mtx

Parameters for the HUL matrix trigger board (firmware MTX3D-E03E42) and the programs that write them.
The control software is [jparc-saphire/hul-mtx3d](https://github.com/jparc-saphire/hul-mtx3d), kept as a submodule
at a pinned commit. It is built against hul-common-lib. The FPGA firmware is not kept here.

| Path | Purpose |
|---|---|
| `hul-mtx3d/` | submodule: the program sources (`software/`) |
| `software/` | the programs built by `build-tools.sh` and `build-info.json`; ignored by Git |
| `build-tools.sh` | builds the programs from the submodule against an installed hul-common-lib |
| `param/` | parameter files for E88 |
| `tools/` | programs that make the parameter files from the SC x MRPC acceptance (no board access) |

## Build

```bash
git submodule update --init hul/mtx/hul-mtx3d          # if the repository was cloned without --recurse-submodules
amaneq/build-control-tools.sh <work-dir>                # builds hul-common-lib at the pinned commit, if not done yet
hul/mtx/build-tools.sh <work-dir>/hul-common-lib/install
```

The script copies `software/` of the submodule to `hul/mtx/software/` and builds there, so the submodule stays clean.
It records the commit, the hul-common-lib commit and library SHA-256, and the SHA-256 of every program in
`hul/mtx/software/build-info.json`. It refuses a submodule with local changes or at another commit than the pinned one.
Nothing here talks to the board.

## Making the matrix tables

The 2D tables come from the SC x MRPC acceptance: occupied bins of a reference histogram become the narrow mask, and the mask
grown by one bin becomes the 1-bin mask. Nothing in `tools/` talks to the board.

```bash
root -l -b -q 'hul/mtx/tools/export_matrix_histograms.C("<histograms.root>", "<dir>")'           # bins and summary as CSV
ROOT_INCLUDE_PATH=<custom-plot>/root \
  root -l -b -q 'hul/mtx/tools/matrix_acceptance_overlay.C("<histograms.root>", "<key>", "<dir>")' # masks and a figure
hul/mtx/tools/prepare_reverse_matrix.py --histograms <dir> --routing <pairs.csv> --output <new dir>
```

`link_mtx_inputs.py` links the HUL-MTX block of the wiring sheet to the SC and MRPC clusters by signal label and writes the pairs
with the HUL bank and channel labels of a mask (`--corrected-sc-labels` applies the corrected labels of the last SC groups):

```bash
hul/mtx/tools/link_mtx_inputs.py --sheet2 <sheet.csv> --members <members.csv> --logical-bindings <bindings.csv> \
  [--corrected-sc-labels] --output <new dir>
```

`prepare_reverse_matrix.py` writes the pairs and runs `make_mtx_tables.py` into `<new dir>/param`, decodes the two 2D tables
again, and records the generator's git blob in `validation-summary.json`. `make_mtx_tables.py` can also be run on a pairs CSV
directly (see its header). `matrix_field_overlay.C` compares the masks of two field settings. The two ROOT macros that draw
figures use `PlotStyle.h` from the custom-plot library (its `root/` directory).

## Use

Every program takes the board address as the first argument:

| Program | Arguments | Board access |
|---|---|---|
| `debug` | `<ip>` | reads the firmware ID and version |
| `load_register` | `<ip> <register_file>` | writes the delay/width generator settings |
| `load_nimo` | `<ip> <register_file>` | writes the NIM output selection |
| `set_nimo` | `<ip> <signal> <port>` | writes one NIM output selection |
| `load_matrix2d` | `<ip> <matrix_file> <1\|2>` | writes a 2D matrix pattern |
| `load_matrix3d` | `<ip> <matrix_file>` | writes the 3D matrix pattern |

The programs do not validate their files (a missing or unknown key writes default or garbage values, a long matrix file overruns a buffer),
so write through `mtxctl.py`, which checks the file first, records every write, and never retries:

```bash
hul/mtx/mtxctl.py check matrix2d hul/mtx/param/v2/matrix2d_narrow.txt                 # no board access
hul/mtx/mtxctl.py version --ip <ip> --out <new dir>                                   # read only
hul/mtx/mtxctl.py write matrix2d <file> --index 1 --ip <ip> --out <new dir> [--state-dir DIR]
```

The board address is given on the command line or in `HUL_MTX_IP`. The matrix patterns and the delay/width registers are write-only
through these programs: a successful write means that no program error was seen, not that the board holds the pattern.
`script/nimo.sh FILE`, `script/dwg.sh FILE`, `script/mtx2d1.sh FILE` and `script/mtx2d2.sh FILE` write a NIM output file, a delay/width
generator file, or a 2D matrix file to matrix 2D-1 or 2D-2 through `mtxctl.py write`
(a bare name is looked up in `param/`, then `param/v2/`). They take the board address from `HUL_MTX_IP` or from `script/board.env`
(`HUL_MTX_IP=...`, ignored by Git) and keep the report in `hul/mtx/evidence/` (ignored by Git: it holds the board address).
`tests/test_mtxctl.py` runs `mtxctl.py` against fake programs. `param/nimo-trig.txt` puts the triggers of matrix 2D-1, 2D-2 and 3D on NIM OUT1..3.
