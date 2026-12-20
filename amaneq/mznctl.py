#!/usr/bin/env python3
"""Read and set the settings of the Str-HRTDC mezzanines that matter for the data.

Reads, for every mezzanine named in a mezzanine configuration, the firmware version (0xE010) and the control register
(0x2010). With the firmware without ToT ("wotot"), bit 2 of the control register swaps the leading and trailing edges
of all 32 channels of that mezzanine. The register returns to 0 when the mezzanine FPGA is reloaded and at every
`sync_reset`, so it has to be set and read back before every run.

  mznctl.py survey      --manifest M --config C --reader read_mzn_register --out DIR     read only
  mznctl.py check       --manifest M --config C --reader read_mzn_register --out DIR     read only; exit 1 if it differs from C
  mznctl.py set         --manifest M --config C --reader ... --writer write_mzn_register --out DIR --yes   writes bit 2 only

Every HR-TDC board of the setup must be in the configuration, each listed mezzanine with an explicit inversion (0 or 1), so that no
mezzanine is left out: `check` and `set` refuse an incomplete configuration, `set` writes and reads back every one.
Only bit 2 is changed (read-modify-write); bit 0 (LUT bypass) and bit 1 (automatic page switch) keep their values.
The tools are amaneq-soft's read_mzn_register / write_mzn_register (see build-control-tools.sh).
"""
import argparse
import contextlib
import fcntl
import json
import pathlib
import re
import subprocess
import sys
import time

import yaml

VERSION_ADDRESS = 0xE010
CONTROL_ADDRESS = 0x2010
INVERT_BIT = 0x4
SLOT_NAMES = {'up': 'MZN-U', 'low': 'MZN-L'}
FIRMWARE = {0x804c0209: 'ToT', 0x804d0209: 'wotot'}


class MznError(RuntimeError):
    pass


class BoardLockBusy(MznError):
    pass


@contextlib.contextmanager
def board_access_lock(path):
    """Fail before board access if another cooperating tool owns this lock.

    All tools must use the same path. Direct vendor tools need an external
    flock wrapper; advisory locks cannot protect against uncooperative callers.
    """
    if not path:
        yield
        return
    with open(path, 'a+') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BoardLockBusy('board access lock is busy: ' + str(path))
        yield


def default_run(command, timeout=20):
    p = subprocess.run([str(c) for c in command], capture_output=True, text=True, timeout=timeout)
    text = p.stdout + p.stderr
    if p.returncode or '#E' in text:
        raise MznError('command failed: ' + text)
    return text


def read_register(run, reader, ip, slot, address, nbytes):
    text = run([reader, ip, slot, '%x' % address, str(nbytes)])
    found = re.findall(r'Read register \(%s\): \d+ \(0x([0-9a-fA-F]+)\)' % SLOT_NAMES[slot], text)
    if len(found) != 1:
        raise MznError('unusable register response: ' + text)
    value = int(found[0], 16)
    if value == 0xeeeeeeee:
        raise MznError('register read returned the error pattern: ' + text)
    return value


def load_config(path):
    """Returns {'expected_version': int|None, 'boards': {name: {slot: {'inversion': 0|1|None}}}}."""
    raw = yaml.safe_load(pathlib.Path(path).read_text()) or {}
    expected = raw.get('expected_version')
    boards = {}
    for name, entry in (raw.get('boards') or {}).items():
        entry = entry or {}
        slots = entry.get('slots', ['up', 'low'])
        inversion = entry.get('inversion')
        row = {}
        for slot in slots:
            if slot not in SLOT_NAMES:
                raise ValueError(f'{name}: slot must be up or low, not {slot!r}')
            value = inversion.get(slot) if isinstance(inversion, dict) else inversion
            if value is not None and value not in (0, 1, False, True):
                raise ValueError(f'{name}/{slot}: inversion must be 0 or 1')
            row[slot] = {'inversion': None if value is None else int(value)}
        if isinstance(inversion, dict) and set(inversion) - set(slots):
            raise ValueError(f'{name}: inversion given for a slot that is not listed')
        boards[name] = row
    return {'expected_version': expected, 'boards': boards}


def completeness(config, hrtdc_names):
    """Problems that would leave a mezzanine without a setting: an HR-TDC board of the setup that the configuration does not
    name, and a listed mezzanine without an explicit inversion (0 or 1)."""
    problems = [f'{name}: HR-TDC board of the setup is not in the mezzanine configuration' for name in sorted(set(hrtdc_names) - set(config['boards']))]
    for name, slots in config['boards'].items():
        problems += [f'{name}/{slot}: no inversion value (0 or 1) in the configuration' for slot, row in slots.items() if row['inversion'] is None]
    return problems


def survey(run, reader, endpoints, config):
    """Reads version and control of every configured mezzanine. Read only."""
    result = {}
    for name, slots in config['boards'].items():
        if name not in endpoints:
            raise ValueError(f'{name}: not a board of the manifest')
        result[name] = {}
        for slot in slots:
            ip = endpoints[name]
            version = read_register(run, reader, ip, slot, VERSION_ADDRESS, 4)
            control = read_register(run, reader, ip, slot, CONTROL_ADDRESS, 1)
            result[name][slot] = {'version': '0x%08x' % version, 'firmware': FIRMWARE.get(version, 'unknown'),
                                  'control': control, 'inversion': 1 if control & INVERT_BIT else 0}
    return result


def mismatched(found, config):
    """Mezzanines whose polarity inversion differs from the configuration and that `apply` can set (the firmware has the
    inversion, or the configuration asks for none). These are the problems of `evaluate` that writing fixes."""
    out = []
    for name, slots in found.items():
        for slot, row in slots.items():
            want = config['boards'][name][slot]['inversion']
            if want is None or row['inversion'] == want:
                continue
            if want and row['firmware'] != 'wotot':
                continue
            out.append((name, slot))
    return out


def evaluate(found, config):
    """Compares a survey with the configuration. Returns (problems, warnings)."""
    problems, warnings = [], []
    expected = config.get('expected_version')
    for name, slots in found.items():
        for slot, row in slots.items():
            where = f'{name}/{slot}'
            if expected is not None and int(row['version'], 16) != int(expected):
                warnings.append(f"{where}: firmware version {row['version']}, expected 0x{int(expected):08x}")
            want = config['boards'][name][slot]['inversion']
            if want is None:
                continue
            if row['firmware'] != 'wotot' and want:
                problems.append(f"{where}: polarity inversion is requested but the firmware is {row['firmware']} ({row['version']})")
            elif row['inversion'] != want:
                problems.append(f"{where}: polarity inversion is {row['inversion']}, configured {want}")
    return problems, warnings


def apply(run, reader, writer, endpoints, config):
    """Sets bit 2 of the control register of every mezzanine with a configured inversion, then reads it back. Writes."""
    plan = []
    for name, slots in config['boards'].items():
        for slot, setting in slots.items():
            want = setting['inversion']
            if want is None:
                continue
            ip = endpoints[name]
            version = read_register(run, reader, ip, slot, VERSION_ADDRESS, 4)
            if want and FIRMWARE.get(version) != 'wotot':
                raise MznError(f'{name}/{slot}: firmware 0x{version:08x} has no polarity inversion; nothing written')
            plan.append((name, slot, ip, want))
    done = []
    for name, slot, ip, want in plan:
        old = read_register(run, reader, ip, slot, CONTROL_ADDRESS, 1)
        new = (old | INVERT_BIT) if want else (old & ~INVERT_BIT & 0xff)
        entry = {'board': name, 'slot': slot, 'old': old, 'new': new, 'written': new != old}
        if new != old:
            run([writer, ip, slot, '%x' % CONTROL_ADDRESS, '%x' % new, '1'])
        back = read_register(run, reader, ip, slot, CONTROL_ADDRESS, 1)
        entry['read_back'] = back
        if back != new:
            raise MznError(f'{name}/{slot}: wrote 0x{new:x}, read back 0x{back:x}')
        done.append(entry)
    return done


def record(found):
    """Compact form for the run record: {board: {slot: {version, control, inversion}}}."""
    return {name: {slot: {k: row[k] for k in ('version', 'firmware', 'control', 'inversion')} for slot, row in slots.items()}
            for name, slots in found.items()}


def hrtdc_boards_of(manifest_path):
    manifest = yaml.safe_load(pathlib.Path(manifest_path).read_text())
    return [name for name, b in manifest['operational_control']['boards'].items() if b.get('role') == 'hrtdc']


def endpoints_of(manifest_path):
    manifest = yaml.safe_load(pathlib.Path(manifest_path).read_text())
    return {name: src['endpoint'] for name, src in manifest['data_sources'].items()}


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('action', choices=['survey', 'check', 'set'])
    ap.add_argument('--board-lock', help='shared board-access lock; refuse access when busy')
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--config', required=True)
    ap.add_argument('--reader', required=True, help='amaneq-soft read_mzn_register')
    ap.add_argument('--writer', help='amaneq-soft write_mzn_register (set only)')
    ap.add_argument('--out', required=True, help='new directory for report.json')
    ap.add_argument('--yes', action='store_true', help='set: confirm that the registers are written')
    args = ap.parse_args(argv)
    if args.action == 'set' and not (args.writer and args.yes):
        ap.error('set needs --writer and --yes')
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    report = {'action': args.action, 'time': time.time(), 'result': 'FAIL'}
    rc = 2
    try:
        config = load_config(args.config)
        endpoints = endpoints_of(args.manifest)
        report['incomplete'] = completeness(config, hrtdc_boards_of(args.manifest))
        if report['incomplete'] and args.action != 'survey':
            raise MznError('the mezzanine configuration is incomplete; nothing written: ' + '; '.join(report['incomplete']))
        with board_access_lock(args.board_lock):
            if args.action == 'set':
                report['written'] = apply(run, args.reader, args.writer, endpoints, config)
            found = survey(run, args.reader, endpoints, config)
        report['mezzanines'] = record(found)
        problems, warnings = evaluate(found, config)
        report.update(problems=problems, warnings=warnings)
        rc = 1 if problems and args.action != 'survey' else 0
        report['result'] = 'OK' if rc == 0 else 'MISMATCH'
    except (MznError, ValueError, OSError, subprocess.SubprocessError) as exc:
        report['error'] = str(exc)
    (out / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
    for line in report.get('problems', []) + report.get('warnings', []) + ([report['error']] if 'error' in report else []):
        print('#W: ' + line, file=sys.stderr)
    print(report['result'], str(out / 'report.json'))
    return rc


if __name__ == '__main__':
    sys.exit(main())
