#!/usr/bin/env python3
"""Manifest-driven multi-board status, conditional HR-TDC preparation, reconfiguration of every AMANEQ board and HBF run.

run starts only from a clean tagged checkout of this repository (nestdaq/lib/release_info.py); --allow-untagged starts a
test anyway and the run list entries record that. The check comes before any board is touched. After the boards are
inspected, the status is written to <out>/preflight.json and given to the chain, whose run list entries (nestdaq/lib/runrecord.py)
copy it: firmware identity and links of every board, and with --hul-trgctl the firmware version of the HUL trigger board
(trgctl.py version, a read only access).
"""
import argparse
import contextlib
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'nestdaq/lib'))
from run_storage import output_path
import release_info
sys.path.insert(0,str(ROOT/'amaneq'))
import mznctl


def invoke(command, events, timeout=10):
    event = {'time': time.time(), 'command': list(map(str, command))}
    events.append(event)
    try:
        p = subprocess.run(event['command'], capture_output=True, text=True, timeout=timeout)
        event.update(rc=p.returncode, output=p.stdout + p.stderr)
    except Exception as exc:
        event.update(rc=None, error=str(exc))
        raise
    if p.returncode or '#E' in event['output']:
        raise RuntimeError('command failed: ' + event['output'])
    return event['output']


def read(reader, ip, address, width, events):
    text = invoke([reader, ip, '%08x' % address, str(width)], events)
    values = re.findall(r'\(0x([0-9a-fA-F]+)\)', text)
    if len(values) != 1 or 'eeeeeeee' in text.lower():
        raise RuntimeError('unusable register response: ' + text)
    return int(values[0], 16)


def inspect(board, reader, events):
    ip = board['endpoint']
    route = invoke(['ip', 'route', 'get', ip], events)
    if ('dev ' + board['interface']) not in route or ('src ' + board['source']) not in route:
        raise RuntimeError('route/source mismatch for ' + ip)
    identity = read(reader, ip, board['identity_address'], 4, events)
    if identity != board['identity_value']:
        raise RuntimeError('firmware identity mismatch for ' + ip)
    row = {'endpoint': ip, 'serial': board['serial'], 'identity': identity}
    row['links'] = [read(reader, ip, address, 4, events) for address in [0, 0x00500000, 0x00600000]]
    mask = board.get('link_mask')
    # An unknown mask is reported, never assumed: the board counts as not linked.
    row['linked'] = mask is not None and all(v & mask == mask for v in row['links'])
    if board['role'] == 'hrtdc':
        row['control'] = read(reader, ip, 0x20300000, 1, events)
        row['ddr_status'] = read(reader, ip, 0x20400000, 1, events)
        row['ready'] = row['linked'] and row['control'] == 12 and row['ddr_status'] == 3
    else:
        row['ready'] = row['linked']
    return row


def reconfig_write(command, events, timeout=15):
    """Ask a board to reload its FPGA from flash (BCT reconfiguration register, or the mezzanine's through the bus bridge).

    The board starts reloading as soon as it takes the write, so the reply usually times out: that is expected. A bus
    error means the bus controller never took the request (it is stuck); only a power cycle or a reset from the root
    over the MIKUMARI link clears that, so it stops the action."""
    event = {'time': time.time(), 'command': list(map(str, command))}
    events.append(event)
    try:
        p = subprocess.run(event['command'], capture_output=True, text=True, timeout=timeout)
        event.update(rc=p.returncode, output=p.stdout + p.stderr)
    except Exception as exc:
        event.update(rc=None, error=str(exc))
        raise
    if 'bus error' in event['output'].lower():
        raise RuntimeError('bus error on the reconfiguration request (the bus controller is stuck; a power cycle is needed): '
                           + ' '.join(event['command'][1:]))
    if p.returncode:
        raise RuntimeError('reconfiguration request failed: ' + event['output'])
    return event['output']


def wait_for(check, seconds, interval=2):
    """Seconds until check() returns true, or None after the time limit. A failing check (a board still loading) counts as false."""
    start = time.monotonic()
    while True:
        try:
            if check():
                return round(time.monotonic() - start, 1)
        except Exception:
            pass
        if time.monotonic() - start >= seconds:
            return None
        time.sleep(interval)


def reconfigure(boards, reader, reconfig_fpga, reconfig_mzn, events, wait=60, mzn_gap=5, log=None, skip_mzn=()):
    """Reload every AMANEQ base FPGA from flash: the root first, then (after its links are back) every other board. Reloading
    an HR-TDC base resets the logic of its mezzanines (forced reset), but does not reload them from flash. Only with
    reconfig_mzn are the HR-TDC mezzanines reloaded too (one at a time, with a pause in between, before the base): the
    mezzanine starts reloading about 150 ns before it answers the bus bridge, and on some boards it does not answer at all,
    so the bus controller of the base waits for ever. Reads only identity and link registers, never a mezzanine (a mezzanine
    that is still loading does not answer the bus bridge either). The caller holds the board-access lock, so the scaler
    monitor does not read meanwhile.

    log (a dict) is filled as the work goes on, so that it is kept when an exception stops it. A board whose bus controller
    answers a request with a bus error is left out from then on (no more requests, not waited for) and listed in
    log['stuck']; the other boards go on. A stuck root stops everything. The mezzanines of the boards in skip_mzn are not
    reloaded (their base still is). Returns the names of the stuck boards."""
    log = {} if log is None else log
    log.update(started=time.time(), requests=[], stuck=[], mezzanines=bool(reconfig_mzn),
               skipped_mezzanines=sorted(skip_mzn) if reconfig_mzn else [])
    root_name, root = next((n, b) for n, b in boards.items() if b['role'] == 'root')

    def request(name, fpga, command):
        if name in log['stuck']:
            return
        entry = {'board': name, 'fpga': fpga, 'time': time.time()}
        log['requests'].append(entry)
        try:
            reconfig_write(command, events)
        except RuntimeError as exc:
            if 'bus error' not in str(exc) or name == root_name:
                raise
            entry['error'] = str(exc)
            log['stuck'].append(name)
            print(f'#W: {name}: {exc}; left out', file=sys.stderr)

    def live():
        return [b for n, b in boards.items() if n not in log['stuck']]

    def identity_back(board):
        return read(reader, board['endpoint'], board['identity_address'], 4, events) == board['identity_value']

    def all_linked():
        return all(inspect(board, reader, events)['linked'] for board in live())

    def step(key, check, what):
        log[key] = wait_for(check, wait)
        if log[key] is None:
            raise RuntimeError(f'{what} not back within {wait} s after the reconfiguration')

    request(root_name, 'base', [reconfig_fpga, root['endpoint']])
    step('root_back_seconds', lambda: identity_back(root), 'root firmware identity')
    step('links_back_after_root_seconds', all_linked, 'board links')
    others = [(n, b) for n, b in boards.items() if b['role'] not in ('root', 'hrtdc')]
    hrtdc = [(n, b) for n, b in boards.items() if b['role'] == 'hrtdc']
    for name, board in others:
        request(name, 'base', [reconfig_fpga, board['endpoint']])
    for name, board in hrtdc:
        if reconfig_mzn and name not in skip_mzn:
            for slot in ('up', 'low'):
                request(name, slot, [reconfig_mzn, board['endpoint'], slot])
                if name not in log['stuck']:
                    time.sleep(mzn_gap)
        request(name, 'base', [reconfig_fpga, board['endpoint']])
    step('boards_back_seconds', lambda: all(identity_back(b) for n, b in others + hrtdc if n not in log['stuck']),
         'firmware identity of the boards')
    step('links_back_seconds', all_linked, 'board links')
    log['ended'] = time.time()
    return list(log['stuck'])


def capture_with_receiver_output(reader, writer, receiver_ip, root_ip, command, events):
    """Real B2TT only: enable bit 2, verify, capture, confirm HBF off, restore."""
    address = 0x30100000
    original = read(reader, receiver_ip, address, 1, events)
    if original not in (0, 4):
        raise RuntimeError('Receiver control must be real-source idle/output-only (0 or 4)')
    changed = original == 0
    if changed:
        invoke([writer, receiver_ip, '%08x' % address, '04', '1'], events)
    if read(reader, receiver_ip, address, 1, events) != 4:
        raise RuntimeError('Receiver output enable readback mismatch; stop without repeated writes')
    try:
        invoke(command, events, timeout=None)
    finally:
        if read(reader, root_ip, 0x00b00000, 1, events) != 0:
            raise RuntimeError('Root HBF state uncertain; stop further writes')
        if changed:
            invoke([writer, receiver_ip, '%08x' % address, '00', '1'], events)
        if read(reader, receiver_ip, address, 1, events) != original:
            raise RuntimeError('Receiver control restoration mismatch; stop without retry')


def filter_only_outcome(out, workers, runs):
    """Check the chain report after STOP. No polling of open data files."""
    path = out / 'timeframe' / 'report.json'
    summaries = json.loads(path.read_text()).get('side_filter_summaries', {}) if path.exists() else {}
    active = set()
    incomplete = False
    for name, summary in summaries.items():
        if summary.get('error') or summary.get('unreadable') or summary.get('send_failed'):
            incomplete = True
        if summary.get('bytes_out', 0) > 0:
            active.add(name)
    if not active:
        return {'result': 'NO_DATA', 'note': 'No filter output confirmed by worker summaries.'}
    if incomplete or len(active) != workers * runs:
        return {'result': 'FILTER_INCOMPLETE', 'note': 'Check missing, empty or failed filter outputs in the chain report.'}
    return {'result': 'FILTER_ONLY', 'note': 'Filter workers reported output. No main file was requested.'}


def capture_outcome(out, data_file, webctl, no_file=False):
    """Result of a timeframe run from what it left behind, not only from the process exit codes.

    The data file of the run number given at the start and the RUN hooks of the web controller tell whether
    data can exist: a session ended without any RUN, or a fixed capture that wrote no file, has no data.
    A session started with --no-file writes no file on purpose: its result is NO_FILE.
    """
    if no_file:
        info = {'result': 'NO_FILE', 'data_file_exists': False}
        if webctl:
            path = out / 'timeframe' / 'hooks.jsonl'
            hooks = [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []
            info['runs_started'] = sum(1 for h in hooks if h.get('event') == 'post-run' and h.get('status') == 'OK')
        return info
    info = {'data_file_exists': data_file.exists()}
    if info['data_file_exists']:
        info['data_file_bytes'] = data_file.stat().st_size
    if webctl:
        # The hooks append to hooks.jsonl at every RUN/STOP; read it directly, since the chain report lacks the
        # hooks when the chain itself ended with an error.
        path = out / 'timeframe' / 'hooks.jsonl'
        hooks = [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []
        info['runs_started'] = sum(1 for h in hooks if h.get('event') == 'post-run' and h.get('status') == 'OK')
    if info['data_file_exists'] and info['data_file_bytes'] > 0:
        info['result'] = 'CAPTURE_COMPLETED_REQUIRES_DECODE'
    elif webctl and info['runs_started'] > 0:
        # RUN was pressed; the run number may have been changed in the page, so the data is under another name.
        info['result'] = 'CAPTURE_COMPLETED_REQUIRES_DECODE'
        info['note'] = 'no data file for the starting run number; the run number was changed in the web controller?'
    else:
        info['result'] = 'NO_DATA'
    return info


def acquire_board_lock(access, args, out, result):
    """Retry acquisition only. Never replay board commands or bypass the lock."""
    automatic = args.action == 'reconfig' and os.environ.get('E88_AUTO_RECONFIG') == '1'
    deadline = time.monotonic() + 30
    marker = out / 'waiting-for-board-lock'
    retries = 0
    try:
        while True:
            try:
                access.enter_context(mznctl.board_access_lock(args.board_lock))
                return
            except mznctl.BoardLockBusy:
                if not automatic:
                    raise
                if not retries:
                    marker.touch()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.5, remaining))
                if time.monotonic() >= deadline:
                    break
                retries += 1
        result['board_lock_timeout'] = True
        raise mznctl.BoardLockBusy('AMANEQ board access lock still busy after 30 seconds')
    finally:
        if automatic:
            result['board_lock_retries'] = retries
            marker.unlink(missing_ok=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('action', choices=['status', 'prepare', 'reconfig', 'run'])
    ap.add_argument('--manifest', default=str(ROOT / 'config/local/setup.yaml'))
    ap.add_argument('--reader', required=True)
    ap.add_argument('--board-lock', help='shared board-access lock during preflight and preparation')
    ap.add_argument('--initialize')
    ap.add_argument('--reconfig-fpga', metavar='TOOL', help='reconfig: hul-common-lib reconfig_fpga (reloads a base FPGA from flash)')
    ap.add_argument('--reconfig-mzn', metavar='TOOL', help='reconfig: amaneq-soft reconfig_mzn; also reload the HR-TDC mezzanines from flash through the bus bridge (not by default: on some boards this stops the bus controller until a power cycle)')
    ap.add_argument('--reconfig-wait', type=float, default=60, metavar='S', help='reconfig: longest wait for identities and links to come back (default 60 s)')
    ap.add_argument('--mzn-gap', type=float, default=5, metavar='S', help='reconfig: pause after each mezzanine request (default 5 s)')
    ap.add_argument('--skip-mzn-reconfig', action='append', default=[], metavar='BOARD', help='reconfig with --reconfig-mzn: do not reload the mezzanines of this HR-TDC board (its base is still reloaded); repeat for more boards')
    ap.add_argument('--writer', help='pinned hul-common-lib write_register; required for run')
    ap.add_argument('--set-hbfstate')
    ap.add_argument('--out', required=True, help='new evidence directory; never reused')
    ap.add_argument('--seconds', type=float, default=10)
    ap.add_argument('--run-number', type=int, help='required for default timeframe run; explicit E88 number')
    ap.add_argument('--data-dir', help='TF data directory; default from setup manifest')
    ap.add_argument('--webctl', metavar='ADDR:PORT', help='timeframe run controlled from daq-webctl at this address instead of a fixed --seconds capture')
    ap.add_argument('--builder', choices=['timeframe','separate-stf'], default='timeframe', help='run output topology (default: TimeFrameBuilder over every data source)')
    ap.add_argument('--sc-filter-prescale', type=int, metavar='N', help='timeframe run: also write run<NNNNNN>_sc.dat with the SC coincidence filter on the side output; N: unbiased prescale (>= 1)')
    ap.add_argument('--e88-param', help='E88 parameter index for the SC filter (required with --sc-filter-prescale) and the online analyzer')
    ap.add_argument('--prescale-filter', type=int, metavar='N', help='timeframe run: also write run<NNNNNN>_ps.dat with 1 of N time frames (plain prescale on the side output)')
    ap.add_argument('--analyzer-http', metavar='ADDR:PORT', help='timeframe run: run the sampled live monitor and serve its histograms here')
    ap.add_argument('--filter-kind', choices=['sc', 'sc-mrpc', 'sc-mrpc-pairs', 'e16-sc', 'b2tt-sc', 'b2tt-sc-qa', 'b2tt-sc-win', 'trigger'], default='sc', help='timeframe run: kind of the side-output filter given by --sc-filter-prescale at the start')
    ap.add_argument('--filter-sc-pair-window', type=float, metavar='NS', help='timeframe run: SC pair window of the side-output filter [ns] (default: sc_pair_window of the E88 settings); see run-timeframe-chain.py')
    ap.add_argument('--filter-mrpc-pair-window', type=float, metavar='NS', help='timeframe run: MRPC pair window of the side-output filter [ns] (default: mrpc_pair_window of the E88 settings)')
    ap.add_argument('--filter-sc-mrpc-window', metavar='LO,HI', help='timeframe run: t(MRPC pair) - t(SC pair) range of the side-output filter [ns] (default: e88sw_mrpc of the E88 settings); write --filter-sc-mrpc-window=LO,HI when LO is negative')
    ap.add_argument('--filter-e16-sc-window', metavar='LO,HI', help='timeframe run: t(SC pair) - t(E16 trigger accept) range of the side-output filter [ns] (default: e16_sc of the E88 settings); write --filter-e16-sc-window=LO,HI when LO is negative')
    ap.add_argument('--filter-b2tt-sc-gate', metavar='LO,HI', help='timeframe run: t(SC pair) - time predicted from the B2TT record [ns] of the b2tt-sc filter (default: b2tt_sc of the E88 settings); write --filter-b2tt-sc-gate=LO,HI')
    ap.add_argument('--filter-b2tt-slope', type=float, metavar='X', help='timeframe run: E88 ns per E16 tick of the b2tt-sc filter (default: b2tt_slope of the E88 settings)')
    ap.add_argument('--filter-b2tt-records', type=int, metavar='N', help='timeframe run: B2TT records of the lower edge in each b2tt-sc filter device (default: b2tt_records of the E88 settings)')
    ap.add_argument('--initial-filter-settings', metavar='KIND:N', help='timeframe run: kind and prescale factor the side-output filter starts with (the settings of the previous session; session-server adds it); see run-timeframe-chain.py')
    ap.add_argument('--filter-workers', type=int, default=1, help='timeframe run: number of filter devices side by side, each with its own output files')
    ap.add_argument('--filter-only-qa', action='store_true', help='start the filter-only QA preset with 10 workers and a 1 percent whole-frame sample')
    ap.add_argument('--filter-without-file', action='store_true', help='timeframe run, with --no-file: keep the side-output filter; its files are then the only output')
    ap.add_argument('--monitor-prescale', type=int, help='offer one in N frames to the live monitor (default 32)')
    ap.add_argument('--dqm-bind', metavar='IPV4:PORT', help='timeframe run, bind the sampled live output here for an online monitor on another host (see run-timeframe-chain.py)')
    ap.add_argument('--no-file', action='store_true', help='timeframe run: write no run file (side-output filters are skipped; the online analyzer reads the data stream)')
    ap.add_argument('--allow-untagged', action='store_true', help='run: start although this checkout is not a clean tag (a test); recorded in the report and in the run list entries')
    ap.add_argument('--hul-trgctl', metavar='TRGCTL', help='run: path of hul/trigger/trgctl.py; reads the HUL trigger firmware version (read only) for the run list entries (needs HUL_TRIGGER_IP)')
    ap.add_argument('--mezzanines', metavar='CONFIG', help='status/run: read version and control register of the HR-TDC mezzanines named in this file (read only); run refuses if a configured polarity inversion differs; needs --mzn-reader')
    ap.add_argument('--mzn-reader', metavar='TOOL', help='amaneq-soft read_mzn_register, for --mezzanines')
    ap.add_argument('--mzn-writer', metavar='TOOL', help='run: amaneq-soft write_mzn_register; when the only differences from --mezzanines are '
                    'polarity inversions, set them (as mznctl.py set) and check again instead of refusing. Writes to the boards')
    ap.add_argument('--hul-state', metavar='DIR', help='run: directory where trgctl.py --state-dir leaves last-register.json and last-nimio.json; the run list entries name the parameter files from it')
    args = ap.parse_args(argv)
    out = pathlib.Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    events, result = [], {'action': args.action, 'boards': {}, 'result': 'FAIL_STOP'}
    access = contextlib.ExitStack()
    try:
        manifest = yaml.safe_load(pathlib.Path(args.manifest).read_text())
        config = manifest['operational_control']
        boards = config['boards']
        for name, board in boards.items():
            binding = manifest['timing_root'] if board['role'] == 'root' else manifest['data_sources'][name]
            board.update(endpoint=binding['endpoint'], serial=binding['serial'])
        result['manifest_sha256'] = hashlib.sha256(pathlib.Path(args.manifest).read_bytes()).hexdigest()
        if args.action == 'run':
            # Before any board is touched: a production run must be reproducible from the repository.
            result['release'] = release_info.check(ROOT, allow_untagged=args.allow_untagged)
        if args.filter_only_qa:
            if args.action != 'run' or args.builder != 'timeframe':
                raise ValueError('--filter-only-qa requires a timeframe run')
            if not args.e88_param or not pathlib.Path(args.e88_param).is_file():
                raise ValueError('Filter only needs --e88-param with an existing parameter index in SESSION_COMMAND')
            # A previous session may have selected off or a narrower gate.
            args.no_file = args.filter_without_file = True
            args.prescale_filter = args.initial_filter_settings = None
            args.filter_kind, args.sc_filter_prescale, args.filter_workers = 'b2tt-sc-qa', 100, 10
            args.filter_sc_pair_window, args.filter_mrpc_pair_window = 10., 16.
            args.filter_sc_mrpc_window = '-5,20'
            args.filter_b2tt_sc_gate = '-1150,-1000'
            args.filter_b2tt_slope, args.filter_b2tt_records = 8.0003242, 500
            result['filter_only'] = True
        if args.seconds <= 0:
            raise ValueError('seconds must be positive')
        if args.action in ('prepare', 'reconfig') and not args.initialize:
            raise ValueError('--initialize is required for ' + args.action)
        if args.action == 'reconfig' and not args.reconfig_fpga:
            raise ValueError('--reconfig-fpga is required for reconfig')
        if args.skip_mzn_reconfig and not args.reconfig_mzn:
            raise ValueError('--skip-mzn-reconfig applies with --reconfig-mzn only')
        if (args.reconfig_fpga or args.reconfig_mzn or args.skip_mzn_reconfig) and args.action != 'reconfig':
            raise ValueError('--reconfig-fpga, --reconfig-mzn and --skip-mzn-reconfig apply to reconfig only')
        unknown = [n for n in args.skip_mzn_reconfig if boards.get(n, {}).get('role') != 'hrtdc']
        if unknown:
            raise ValueError('--skip-mzn-reconfig names no HR-TDC board of the setup: ' + ', '.join(unknown))
        if args.action == 'run' and not args.writer:
            raise ValueError('--writer is required for Receiver output control during run')
        if args.action == 'run' and not args.set_hbfstate:
            raise ValueError('--set-hbfstate is required for run')
        if args.action == 'run' and args.builder == 'timeframe':
            if args.run_number is None:raise ValueError('--run-number is required for timeframe run')
            data_file=output_path(args.data_dir or manifest['shared_timeframe_topology']['storage']['directory'],args.run_number)
            result.update(run_number=args.run_number,data_file=str(data_file))
        elif args.action == 'run' and (args.run_number is not None or args.data_dir is not None):
            raise ValueError('run-number/data-dir options apply to timeframe mode only')
        if args.webctl and (args.action != 'run' or args.builder != 'timeframe'):
            raise ValueError('--webctl applies to the timeframe run only')
        if bool(args.mezzanines) != bool(args.mzn_reader):
            raise ValueError('--mezzanines and --mzn-reader go together')
        if args.mezzanines and args.action in ('prepare', 'reconfig'):
            raise ValueError('--mezzanines applies to status and run only')
        if args.mzn_writer and (args.action != 'run' or not args.mezzanines):
            raise ValueError('--mzn-writer applies to run with --mezzanines only')
        if args.analyzer_http and (args.action != 'run' or args.builder != 'timeframe'):
            raise ValueError('--analyzer-http applies to the timeframe run only')
        if args.analyzer_http:
            result['online_analyzer'] = {'http': args.analyzer_http, 'e88_param': args.e88_param}
        if args.no_file and (args.action != 'run' or args.builder != 'timeframe'):
            raise ValueError('--no-file applies to the timeframe run only')
        if args.dqm_bind and (args.action != 'run' or args.builder != 'timeframe'):
            raise ValueError('--dqm-bind applies to the timeframe run only')
        if args.monitor_prescale is not None and (not (args.dqm_bind or args.analyzer_http) or not 1 <= args.monitor_prescale <= 2147483647):
            raise ValueError('--monitor-prescale requires a monitor and a positive 32-bit integer')
        if args.dqm_bind and args.analyzer_http:
            raise ValueError('--dqm-bind and --analyzer-http are exclusive')
        filter_windows = args.filter_sc_pair_window is not None or args.filter_mrpc_pair_window is not None or args.filter_sc_mrpc_window is not None or args.filter_e16_sc_window is not None or args.filter_b2tt_sc_gate is not None or args.filter_b2tt_slope is not None or args.filter_b2tt_records is not None
        if (args.filter_kind != 'sc' or args.filter_workers != 1 or args.filter_without_file or args.initial_filter_settings or filter_windows) and (args.action != 'run' or args.builder != 'timeframe'):
            raise ValueError('--filter-kind, --filter-workers, --filter-without-file, --initial-filter-settings and the filter windows apply to the timeframe run only')
        result['no_file'] = args.no_file
        if args.sc_filter_prescale is not None or args.prescale_filter is not None:
            if args.action != 'run' or args.builder != 'timeframe':
                raise ValueError('side-output filters apply to the timeframe run only')
            if args.sc_filter_prescale is not None and args.prescale_filter is not None:
                raise ValueError('one side-output filter per session: --sc-filter-prescale or --prescale-filter')
        if args.sc_filter_prescale is not None:
            if args.sc_filter_prescale < 1 or not args.e88_param:
                raise ValueError('--sc-filter-prescale needs N >= 1 and --e88-param')
            result['side_filter'] = {'kind': args.filter_kind, 'prescale': args.sc_filter_prescale, 'e88_param': args.e88_param}
        if args.prescale_filter is not None:
            if args.prescale_filter < 1:
                raise ValueError('--prescale-filter needs N >= 1')
            result['side_filter'] = {'kind': 'prescale', 'prescale': args.prescale_filter}
        if args.action == 'run' and args.builder == 'timeframe' and not args.no_file and 'side_filter' not in result:
            # A run without a filter keeps every time frame; a prescaled side file (--prescale-filter N) is the small copy to analyse first.
            warning = 'no side-output filter: only the full run file is written (add --prescale-filter N, or --sc-filter-prescale N)'
            result.setdefault('warnings', []).append(warning)
            print('#W: ' + warning, file=sys.stderr)
        acquire_board_lock(access, args, out, result)
        if args.action == 'reconfig':
            # Every board must answer, and the root HBF be off (no run), before the first request: a board whose bus
            # controller is stuck cannot take one, and a reconfiguration during a run would cut it.
            result['before'] = {name: inspect(board, args.reader, events) for name, board in boards.items()}
            root = next(b for b in boards.values() if b['role'] == 'root')
            if read(args.reader, root['endpoint'], 0x00b00000, 1, events) != 0:
                raise RuntimeError('Root HBF must be off before a reconfiguration')
            result['reconfig'] = {}
            stuck = reconfigure(boards, args.reader, args.reconfig_fpga, args.reconfig_mzn, events, args.reconfig_wait,
                                args.mzn_gap, result['reconfig'], args.skip_mzn_reconfig)
            # The other boards are checked and prepared as usual; the stuck ones fail the action at the end.
            boards = {name: board for name, board in boards.items() if name not in stuck}
        for name, board in boards.items():
            result['boards'][name] = inspect(board, args.reader, events)
        root = next(b for b in boards.values() if b['role'] == 'root')
        if read(args.reader, root['endpoint'], 0x00b00000, 1, events) != 0:
            raise RuntimeError('Root HBF must be off before preparation/run')
        if not all(row['linked'] for row in result['boards'].values()):
            raise RuntimeError('one or more board links are down')
        if args.mezzanines:
            mzn_config = mznctl.load_config(args.mezzanines)
            mzn_run = lambda cmd: invoke(cmd, events)
            endpoints = {n: b['endpoint'] for n, b in boards.items()}
            found = mznctl.survey(mzn_run, args.mzn_reader, endpoints, mzn_config)
            problems, warnings = mznctl.evaluate(found, mzn_config)
            missing = mznctl.completeness(mzn_config, [n for n, b in boards.items() if b['role'] == 'hrtdc'])
            # Reloading a mezzanine FPGA (power cycle) clears the inversion. With --mzn-writer the run sets it again when
            # that is the only difference; anything else (firmware, an incomplete configuration) still refuses the run.
            if args.mzn_writer and problems and not missing and len(mznctl.mismatched(found, mzn_config)) == len(problems):
                result['mezzanines_set'] = mznctl.apply(mzn_run, args.mzn_reader, args.mzn_writer, endpoints, mzn_config)
                print('#I: mezzanine polarity inversion set: ' + '; '.join(problems), file=sys.stderr)
                found = mznctl.survey(mzn_run, args.mzn_reader, endpoints, mzn_config)
                problems, warnings = mznctl.evaluate(found, mzn_config)
            problems += missing
            result['mezzanines'] = mznctl.record(found)
            for line in warnings:
                result.setdefault('warnings', []).append(line)
                print('#W: ' + line, file=sys.stderr)
            if problems and args.action == 'run':
                raise RuntimeError('mezzanine settings differ from the configuration (run mznctl.py set first): ' + '; '.join(problems))
            for line in problems:
                result.setdefault('warnings', []).append(line)
                print('#W: ' + line, file=sys.stderr)
        if args.action in ('prepare', 'reconfig'):
            for name, board in boards.items():
                if board['role'] != 'hrtdc' or result['boards'][name]['ready']:
                    continue
                text = invoke([args.initialize, board['endpoint'], 'both'], events, timeout=120)
                if not all(mark in text for mark in ['DDR initialize succeeded (MZN-U)', 'DDR initialize succeeded (MZN-D)', 'LUT is ready! (MIF-U)', 'LUT is ready! (MIF-D)']):
                    raise RuntimeError('initialization success markers missing')
                result['boards'][name] = inspect(board, args.reader, events)
        if not all(row['ready'] for row in result['boards'].values()):
            raise RuntimeError('not all boards READY; prepare required')
        if args.action == 'reconfig' and result['reconfig']['stuck']:
            raise RuntimeError('the other boards are READY; a power cycle is needed for '
                               + ', '.join(result['reconfig']['stuck']) + ' (its bus controller is stuck)')
        access.close()  # The monitor can read scalers during the ensuing DAQ session.
        if args.action == 'run':
            preflight = {'time': time.time(), 'manifest_sha256': result['manifest_sha256'], 'boards': result['boards'], 'release': result['release'],
                         'roles': {name: board['role'] for name, board in boards.items()}}
            if 'mezzanines' in result:
                preflight['mezzanines'] = result['mezzanines']
            if args.hul_trgctl:
                version_out = out / 'hul-version'
                invoke([sys.executable, args.hul_trgctl, 'version', '--out', version_out], events, timeout=60)
                version = json.loads((version_out / 'report.json').read_text())
                preflight['hul_trigger'] = {'version': version.get('version'), 'report': str(version_out / 'report.json')}
            (out / 'preflight.json').write_text(json.dumps(preflight, indent=2) + '\n')
            if args.builder == 'timeframe':
                unchecked = set(manifest['data_sources']) - set(boards)
                if unchecked:
                    raise RuntimeError('data sources without a board check: ' + ', '.join(sorted(unchecked)))
                cmd = [sys.executable, str(ROOT/'nestdaq/scripts/run-timeframe-chain.py'), str(out/'timeframe'), '--live', '--seconds', str(args.seconds), '--manifest', str(pathlib.Path(args.manifest).resolve()), '--set-hbfstate', args.set_hbfstate, '--run-number',str(args.run_number),'--data-dir',str(data_file.parent)]
                cmd += ['--preflight', str(out / 'preflight.json')]
                if args.allow_untagged:
                    cmd += ['--allow-untagged']
                if args.hul_state:
                    cmd += ['--hul-state', args.hul_state]
                if args.webctl:
                    cmd += ['--webctl', args.webctl]
                if args.sc_filter_prescale is not None:
                    cmd += ['--sc-filter-prescale', str(args.sc_filter_prescale), '--e88-param', args.e88_param]
                if args.prescale_filter is not None:
                    cmd += ['--prescale-filter', str(args.prescale_filter)]
                if args.analyzer_http:
                    cmd += ['--analyzer-http', args.analyzer_http]
                    if args.e88_param and args.sc_filter_prescale is None:
                        cmd += ['--e88-param', args.e88_param]
                if args.monitor_prescale is not None:
                    cmd += ['--monitor-prescale', str(args.monitor_prescale)]
                if args.dqm_bind:
                    cmd += ['--dqm-bind', args.dqm_bind]
                if args.filter_kind != 'sc':
                    cmd += ['--filter-kind', args.filter_kind]
                if args.initial_filter_settings:
                    cmd += ['--initial-filter-settings', args.initial_filter_settings]
                if args.filter_workers != 1:
                    cmd += ['--filter-workers', str(args.filter_workers)]
                if args.filter_sc_pair_window is not None:
                    cmd += [f'--filter-sc-pair-window={args.filter_sc_pair_window!r}']
                if args.filter_mrpc_pair_window is not None:
                    cmd += [f'--filter-mrpc-pair-window={args.filter_mrpc_pair_window!r}']
                if args.filter_sc_mrpc_window is not None:
                    cmd += [f'--filter-sc-mrpc-window={args.filter_sc_mrpc_window}']   # one token: LO may be negative
                if args.filter_e16_sc_window is not None:
                    cmd += [f'--filter-e16-sc-window={args.filter_e16_sc_window}']   # one token: LO is negative
                if args.filter_b2tt_sc_gate is not None:
                    cmd += [f'--filter-b2tt-sc-gate={args.filter_b2tt_sc_gate}']
                if args.filter_b2tt_slope is not None:
                    cmd += [f'--filter-b2tt-slope={args.filter_b2tt_slope!r}']
                if args.filter_b2tt_records is not None:
                    cmd += [f'--filter-b2tt-records={args.filter_b2tt_records}']
                if args.filter_without_file:
                    cmd += ['--filter-without-file']
                if args.no_file:
                    cmd += ['--no-file']
            else:
                cmd = [sys.executable, str(ROOT/'nestdaq/scripts/run-separate-stf.py'), '--root', root['endpoint'], '--set-hbfstate', args.set_hbfstate, '--on', str(args.seconds), '--summary', str(out/'capture.json')]
                for name, board in boards.items():
                    if board['role'] != 'root':
                        cmd += ['--source', '%s:%s:%s' % (board['endpoint'], board['tdc_type'], out/name)]
            result['builder'] = args.builder
            try:
                # Existing runner guarantees off after any on attempt. Do not time it out here.
                receivers = [b for b in boards.values() if b['role'] == 'receiver']
                if len(receivers) != 1:
                    raise RuntimeError('run currently requires exactly one Receiver')
                capture_with_receiver_output(args.reader, args.writer, receivers[0]['endpoint'], root['endpoint'], cmd, events)
            finally:
                result['root_hbf_post'] = read(args.reader, root['endpoint'], 0x00b00000, 1, events)
            if result['root_hbf_post'] != 0:
                raise RuntimeError('Root HBF was not restored off')
        if args.action != 'run':
            result['result'] = 'READY'
        elif args.builder == 'timeframe':
            result.update(capture_outcome(out, data_file, args.webctl, args.no_file))
            if args.filter_only_qa:
                result.update(filter_only_outcome(out, args.filter_workers, result.get('runs_started', 1)))
        else:
            result['result'] = 'CAPTURE_COMPLETED_REQUIRES_DECODE'
    except Exception as exc:
        result['error'] = str(exc)
    finally:
        access.close()
        result['events'] = events
        (out/'report.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({k:v for k,v in result.items() if k != 'events'}, indent=2))
    return 0 if result['result'] != 'FAIL_STOP' else 2

if __name__ == '__main__':
    sys.exit(main())
