#!/bin/bash
# Write a 2D matrix file to matrix 2D-2 of the HUL-Mtx board with mtxctl.py (check first, then write, evidence kept).
# usage: mtx2d2.sh FILE [--yes]
#   FILE  28 x 64 lines "SCHnn 0|1" (TOF = MRPC, SCH = SC), e.g. matrix2d_narrow.txt, matrix2d_1bin.txt, matrix2d_off.txt
#         (a bare name is looked up in param/, then param/v2/)
# The board address and the evidence directory: see script/common.sh.
# The matrix pattern is write-only: check the trigger on the board afterwards.
set -eu
usage() { sed -n '2,7p' "$0"; }
. "$(dirname "$0")/common.sh"
index=2
write_param matrix2d "$@"
