#!/bin/bash
# Write a NIM output file to the HUL-Mtx board with mtxctl.py (check first, then write, evidence kept).
# usage: nimo.sh FILE [--yes]
#   FILE  OUT1..OUT4 with a signal number 0-7 each, e.g. nimo-trig.txt (a bare name is looked up in param/, then param/v2/)
#         0 Trig3D, 1 Trig2Dveto1, 2 Trig2Dveto2, 3 Trig2D1, 4 Trig2D2, 5 tofOR, 6 schOR, 7 bh2OR
# The board address and the evidence directory: see script/common.sh.
# The NIM output selection is write-only: check the outputs on the board (scope or scaler) afterwards.
set -eu
usage() { sed -n '2,7p' "$0"; }
. "$(dirname "$0")/common.sh"
write_param nimo "$@"
