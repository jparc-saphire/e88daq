#!/bin/bash
# Run a command (in its own process group) only while the DAQ is inactive, and kill the whole group
# if the run mark DATA_DIR/.daq-active appears (written by the RUN hook, see nestdaq/lib/runrecord.py).
# Exit status: the command's, or 99 if killed for the DAQ. Writes the command's output to LOG and its start/end to LOG.guard.
# usage: run_guarded.sh DATA_DIR LOG -- command args...
DATA_DIR=${1:?usage: $0 DATA_DIR LOG -- command args...}; LOG=${2:?usage: $0 DATA_DIR LOG -- command args...}; shift 2; [ "$1" = "--" ] && shift
FLAG=$DATA_DIR/.daq-active
while [ -e $FLAG ]; do sleep 30; done
echo "start $(date +%T) $*" >> $LOG.guard
setsid "$@" > $LOG 2>&1 &
P=$!
while kill -0 $P 2>/dev/null; do
  if [ -e $FLAG ]; then kill -- -$P; sleep 2; kill -9 -- -$P 2>/dev/null; echo "killed $(date +%T) daq-active" >> $LOG.guard; exit 99; fi
  sleep 3
done
wait $P; rc=$?; echo "end $(date +%T) rc=$rc" >> $LOG.guard; exit $rc
