#!/bin/bash
# Write a delay/width generator file to the HUL-Mtx board with mtxctl.py (check first, then write, evidence kept).
# usage: dwg.sh FILE [--yes]
#   FILE  the 26 keys MTX2D1|MTX2D2::Tof|TofExt|Sch|Trig::Delay|Width and MTX3D::Tof|TofExt|Sch|Bh2|Trig::Delay|Width,
#         delay 0-31, width 1-32, LSB 2.857 ns; e.g. dwg_register.txt (a bare name is looked up in param/, then param/v2/)
# The board address and the evidence directory: see script/common.sh.
# The registers are write-only: check the timing on the board (scope) afterwards.
set -eu
usage() { sed -n '2,7p' "$0"; }
. "$(dirname "$0")/common.sh"
write_param register "$@"
