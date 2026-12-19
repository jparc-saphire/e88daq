"""Read the Xilinx SEM (soft error mitigation) state of AMANEQ FPGAs, read only: the Str-HRTDC base FPGAs with their
mezzanines, and optionally the base FPGA of the B2TT receiver and of the MIKUMARI primary (clock root).

The SEM core in the self-diagnosis system (SDS, module 0xC) of each FPGA scrubs the configuration memory and counts
the single-event upsets it corrected. This module reads, per FPGA:
  - the correction count (16 bits, wraps at 2^16; a reconfiguration, a reset or a write to the reset register clears it),
  - the SDS status byte: bit 4 = SEM watchdog alarm (heartbeat lost), bit 5 = uncorrectable error (sticky until reset).
An uncorrectable error is not repaired by the core: the FPGA needs a reconfiguration. The monitor only reports it.

Register addresses (AMANEQ common-src be7935e0, main/ and mzn-impl/ defSelfDiagnosisSystem.vhd; BCT version 0xE010):
  base FPGA, direct RBCP (byte i at address + (i << 16)):
    BCT version 0xE0100000 (4 bytes), SDS status 0xC0000000, SEM correction count 0xC1000000 (2 bytes)
  mezzanine, through the bus bridge of the base FPGA (byte i at address + i):
    BCT version 0xE010 (4 bytes), SDS status 0xC000, SEM correction count 0xC0A0 (2 bytes)

Base-only boards (`sem.base_only`, roles `receiver` and `root`): the same SDS registers (common-src 784244d,
main/defSelfDiagnosisSystem.vhd) are read directly. The identity is checked first with a fixed register per role:
  receiver: build-flavor word 0x31600000 (4 bytes; the BCT version of the receiver image is shared with other images)
  root:     BCT version 0xE0100000 (4 bytes)
Nothing else can be sent to these boards: no write, no bus-bridge transaction, no scaler read.

Safety rules of this reader (a mezzanine that does not answer a bus-bridge request stops the RBCP of the whole board
until a power cycle, and the bridge serves one client at a time):
  - Every address is checked against a fixed allow list before anything is sent; nothing else can be sent.
  - The only bus-bridge command that can be built is the read (0x20). Nothing is written to a mezzanine. The writes
    that are sent go to the bridge registers of the base FPGA (transmit word, execute) and change no setting.
  - No retransmission. A timeout, a bus error or a malformed reply stops the board: it is not accessed again by this
    collector (SEM, scaler and board-health reads alike), and a stop file is left in the archive directory so that a
    restarted collector does not access it either. Remove the file after checking the board and restart to resume.
  - The board and mezzanine firmware identities are checked against configured values before the SEM is read.
  - The caller holds the board-access lock that the scaler reader and the control tools share.
"""
import datetime
import json
import math
import pathlib
import socket
import struct
import sys
import threading
import time

RBCP_PORT = 4660
RBCP_VERSION = 0xFF
CMD_READ, CMD_WRITE = 0xC0, 0x80
FLAG_ACK, FLAG_BUSERR = 0x08, 0x01

BRIDGE = {'up': 0x30000000, 'low': 0x40000000}
TXD, RXD, EXEC = 0x00000000, 0x00100000, 0x01000000
BRIDGE_READ = 0x20

BASE_VERSION = 0xE0100000
BASE_STATUS = 0xC0000000
BASE_SEM_COUNT = 0xC1000000
MZN_VERSION = 0xE010
MZN_STATUS = 0xC000
MZN_SEM_COUNT = 0xC0A0

WATCHDOG_BIT, URE_BIT = 4, 5
COUNT_WRAP = 1 << 16
WRAP_FLOOR = COUNT_WRAP >> 1   # a count that falls from at least this value wrapped; from below it, it was cleared


def count_delta(before, after):
    """Corrections between two reads of the 16-bit count, and whether the count was cleared in between.

    A count that falls was either cleared (a reconfiguration or a reset of the FPGA; the corrections since then are the
    new count) or wrapped past 2^16 (only possible from a high count). Corrections are rare (a few a day), so a clear
    is told from a wrap by the count it falls from.
    """
    if after >= before:
        return after - before, False
    if before >= WRAP_FLOOR:
        return (after - before) % COUNT_WRAP, False
    return after, True


def _base_bytes(address, n):
    return {address + (i << 16) for i in range(n)}


ALLOWED_READS = (_base_bytes(BASE_VERSION, 4) | {BASE_STATUS} | _base_bytes(BASE_SEM_COUNT, 2)
                 | {base + RXD for base in BRIDGE.values()})
ALLOWED_WRITES = {base + TXD + (i << 16) for base in BRIDGE.values() for i in range(4)} | {base + EXEC for base in BRIDGE.values()}
# Roles of the base-only boards: fixed identity register, read set, and the name shown in messages.
RECEIVER_IDENTITY = 0x31600000
ROLES = {'receiver': {'identity': RECEIVER_IDENTITY, 'name': 'B2TT Receiver'},
         'root': {'identity': BASE_VERSION, 'name': 'MIKUMARI Primary'}}
ROLE_READS = {role: frozenset(_base_bytes(info['identity'], 4) | {BASE_STATUS} | _base_bytes(BASE_SEM_COUNT, 2))
              for role, info in ROLES.items()}
ALLOWED_MZN_READS = {MZN_VERSION + i for i in range(4)} | {MZN_STATUS} | {MZN_SEM_COUNT + i for i in range(2)}


class Refused(Exception):
    """An address outside the allow list: nothing was sent."""


class BoardStopped(Exception):
    def __init__(self, ip, reason, detail=''):
        super().__init__(f'{ip}: {reason} {detail}'.strip())
        self.ip, self.reason, self.detail = ip, reason, detail


class StrictRbcp:
    """One board, one connected UDP socket, one byte per transaction, no retransmission."""

    def __init__(self, ip, port=RBCP_PORT, timeout=1.0, reads=None, writes=None):
        self.ip, self.port, self.timeout = ip, port, timeout
        self.reads = ALLOWED_READS if reads is None else frozenset(reads)
        self.writes = ALLOWED_WRITES if writes is None else frozenset(writes)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(timeout)
        self.sock.connect((ip, port))
        self.next_id = 0
        self.sent = 0
        self.last = None    # (command, address, data) of the last packet sent

    def close(self):
        self.sock.close()

    def read(self, address):
        if address not in self.reads:
            raise Refused(f'read 0x{address:08x}')
        return self._transact(CMD_READ, address, b'')

    def write(self, address, byte):
        if address not in self.writes:
            raise Refused(f'write 0x{address:08x}')
        if address in {base + EXEC for base in BRIDGE.values()} and byte != 0:
            raise Refused('bridge execute takes 0')
        return self._transact(CMD_WRITE, address, bytes([byte & 0xff]))

    def _transact(self, command, address, data):
        pid = self.next_id
        self.next_id = (self.next_id + 1) & 0xff
        packet = struct.pack('>BBBBI', RBCP_VERSION, command, pid, 1, address) + data
        self.last = (command, address, data.hex())
        self.sent += 1
        try:
            self.sock.send(packet)
            reply = self.sock.recv(4096)   # a connected socket drops datagrams from other peers
        except socket.timeout:
            raise BoardStopped(self.ip, 'TIMEOUT', f'0x{address:08x}') from None
        except OSError as error:
            raise BoardStopped(self.ip, 'SOCKET_ERROR', f'0x{address:08x} {error}') from None
        if len(reply) < 8:
            raise BoardStopped(self.ip, 'SHORT_REPLY', f'0x{address:08x}')
        ver, flags, rid, length, raddr = struct.unpack('>BBBBI', reply[:8])
        if ver != RBCP_VERSION or rid != pid or raddr != address or length != 1 or (flags & 0xF0) != command:
            raise BoardStopped(self.ip, 'BAD_REPLY', f'0x{address:08x}')
        if not flags & FLAG_ACK:
            raise BoardStopped(self.ip, 'NO_ACK', f'0x{address:08x}')
        if flags & FLAG_BUSERR:
            raise BoardStopped(self.ip, 'BUSERR', f'0x{address:08x}')
        if len(reply) < 9:
            raise BoardStopped(self.ip, 'SHORT_REPLY', f'0x{address:08x}')
        return reply[8]


class Board:
    """Reads of one board: direct base-FPGA registers and mezzanine registers through the bus bridge (read only)."""

    def __init__(self, rbcp):
        self.rbcp = rbcp

    def base(self, address, n):
        return sum(self.rbcp.read(address + (i << 16)) << (8 * i) for i in range(n))

    def bridge_byte(self, slot, mzn_address):
        if mzn_address not in ALLOWED_MZN_READS:
            raise Refused(f'mezzanine read 0x{mzn_address:04x}')
        frame = (BRIDGE_READ << 24) | (mzn_address << 8)
        base = BRIDGE[slot]
        for i in range(4):
            self.rbcp.write(base + TXD + (i << 16), (frame >> (8 * i)) & 0xff)
        try:
            self.rbcp.write(base + EXEC, 0)
        except BoardStopped as stop:
            if stop.reason == 'TIMEOUT':
                raise BoardStopped(stop.ip, 'BRIDGE_EXEC_TIMEOUT', f'{slot} 0x{mzn_address:04x}') from None
            raise
        return self.rbcp.read(base + RXD)

    def mzn(self, slot, address, n):
        return sum(self.bridge_byte(slot, address + i) << (8 * i) for i in range(n))

    def reader(self, fpga):
        return (lambda address, n: self.base(address, n)) if fpga == 'base' else (lambda address, n: self.mzn(fpga, address, n))


def agreed_count(read):
    """The 2-byte count is read byte by byte; a carry between the bytes can tear it. Two equal readings out of up to
    three are taken; None when no two agree."""
    values = [read(), read()]
    if values[0] == values[1]:
        return values[0], values
    values.append(read())
    for a, b in ((0, 2), (1, 2)):
        if values[a] == values[b]:
            return values[a], values
    return None, values


def parse_version(value):
    value = int(value, 0) if isinstance(value, str) else value
    if type(value) is not int or not 0 <= value < 1 << 32:
        raise ValueError('firmware version must be a 32-bit integer (FW ID in bits 31:16, version in 15:0)')
    return value


def parse_versions(value):
    """One version or a non-empty list of accepted versions (for example two firmware variants)."""
    values = value if isinstance(value, list) else [value]
    if not values:
        raise ValueError('at least one firmware version is needed')
    return {parse_version(v) for v in values}


class FpgaState:
    def __init__(self):
        self.count = None
        self.total = 0          # corrections since the monitor started, across wraps and clears of the count
        self.clears = 0         # times the count was seen to fall back (the FPGA was reconfigured or reset)
        self.status = None
        self.ok = False
        self.error = 'not_sampled'
        self.last_success = None


def base_only_targets(cfg, taken):
    """{board: (endpoint, role, expected identity)} of `sem.base_only`, checked against the manifest before any access.

    Each entry names a board of the manifest's operational_control with the same role, and gives the expected identity
    word, which must equal the identity the manifest records for that board (the value daqctl checks). The receiver's
    endpoint is its data source; the root's is timing_root. No other key (no mezzanine slot) is accepted.
    """
    wanted = cfg['sem'].get('base_only') or {}
    if not isinstance(wanted, dict):
        raise ValueError('sem: base_only must map board names to {role, expected_identity}')
    if not wanted:
        return {}
    import yaml
    manifest = yaml.safe_load(pathlib.Path(cfg['manifest']).read_text()) or {}
    control = (manifest.get('operational_control') or {}).get('boards') or {}
    sources = manifest.get('data_sources') or {}
    found = {}
    for name, entry in wanted.items():
        if name in taken:
            raise ValueError(f'sem: {name} is listed twice')
        if not isinstance(entry, dict) or set(entry) != {'role', 'expected_identity'}:
            raise ValueError(f'sem: base_only {name} takes exactly role and expected_identity (base FPGA only)')
        role = entry['role']
        if role not in ROLES:
            raise ValueError(f'sem: unknown role {role!r} of {name} (known: {", ".join(sorted(ROLES))})')
        board = control.get(name)
        if not isinstance(board, dict) or board.get('role') != role:
            raise ValueError(f'sem: {name} is not a {role} board of the manifest')
        identity = parse_version(entry['expected_identity'])
        if board.get('identity_address') != ROLES[role]['identity'] or board.get('identity_value') != identity:
            raise ValueError(f'sem: the identity of {name} differs from the manifest')
        endpoint = (manifest.get('timing_root') or {}).get('endpoint') if role == 'root' else (sources.get(name) or {}).get('endpoint')
        if not endpoint:
            raise ValueError(f'sem: no endpoint for {name} in the manifest')
        found[name] = (endpoint, role, identity)
    return found


class SemMonitor:
    """SEM state of explicit boards and slots. read_all() is called while the board-access lock is held."""

    def __init__(self, cfg, boards, log=sys.stderr, ports=None):
        """`ports` ({board: port}) only replaces the RBCP port per board in tests."""
        options = cfg['sem']
        self.archive_dir = pathlib.Path(cfg['archive_dir'])
        self.stop_dir = self.archive_dir / 'sem-stopped'
        self.port = int(cfg.get('rbcp_port') or RBCP_PORT)
        self.timeout = float(options.get('rbcp_timeout_seconds', 1.0))
        self.every = options.get('every_cycles', 1)
        if not math.isfinite(self.timeout) or not 0 < self.timeout <= 2 or type(self.every) is not int or self.every < 1:
            raise ValueError('sem: rbcp_timeout_seconds must be in (0, 2], every_cycles a positive integer')
        self.base_versions = parse_versions(options['expected_base_version'])
        self.mzn_versions = parse_versions(options['expected_mezzanine_version'])
        wanted = options['boards']
        if not isinstance(wanted, dict) or not wanted:
            raise ValueError('sem: boards must map board names to their slot lists')
        self.targets = {}
        for name, slots in wanted.items():
            if name not in boards:
                raise ValueError(f'sem: {name} is not an HR-TDC board of the mezzanine configuration')
            slots = list(slots or [])
            if len(set(slots)) != len(slots) or set(slots) - set(boards[name][1]):
                raise ValueError(f'sem: slots of {name} must be unique and configured for the scaler as well')
            self.targets[name] = (boards[name][0], slots)
        self.roles = {name: 'hrtdc' for name in self.targets}
        self.identities = {}
        for name, (ip, role, identity) in base_only_targets(cfg, set(self.targets)).items():
            self.targets[name] = (ip, [])
            self.roles[name] = role
            self.identities[name] = identity
        self.ports = dict(ports or {})
        endpoints = [(ip, self.ports.get(name, self.port)) for name, (ip, _) in self.targets.items()]
        if len(set(endpoints)) != len(endpoints):
            raise ValueError('sem: two boards share an endpoint')
        self.log = log
        self.lock = threading.Lock()
        self.state = {(b, f): FpgaState() for b, (_, slots) in self.targets.items() for f in ['base'] + slots}
        self.identified = set()
        self.stopped = {}
        for name in self.targets:
            path = self.stop_dir / f'{name}.json'
            if path.exists():
                self.stopped[name] = {'reason': 'STOP_FILE', 'detail': str(path)}
        for name, why in self.stopped.items():
            print(f'#W: sem: {name} is not accessed: {why["detail"]} (remove it after checking the board)', file=log, flush=True)

    def due(self, index):
        return index % self.every == 0

    def stopped_boards(self):
        """Boards that no reader of the collector may access (the scaler and board health skip them too)."""
        with self.lock:
            return set(self.stopped)

    def _stop(self, name, stop, rbcp):
        record = {'unix': time.time(), 'board': name, 'ip': stop.ip, 'reason': stop.reason, 'detail': stop.detail,
                  'last_sent': rbcp.last if rbcp else None}
        self.stop_dir.mkdir(parents=True, exist_ok=True)
        (self.stop_dir / f'{name}.json').write_text(json.dumps(record) + '\n')
        with self.lock:
            self.stopped[name] = record
        print(f'#E: sem: {name} stopped: {stop.reason} {stop.detail}; the board is not accessed again. '
              f'Check it, then remove {self.stop_dir / (name + ".json")}', file=self.log, flush=True)
        return record

    def read_board(self, name):
        """Reads one board. Returns {fpga: row}; never raises for board problems."""
        ip, slots = self.targets[name]
        fpgas = ['base'] + slots
        if name in self.stopped:
            return {f: {'ok': False, 'error': 'board_stopped'} for f in fpgas}
        rbcp = None
        rows = {}
        role = self.roles[name]
        port = self.ports.get(name, self.port)
        try:
            if role == 'hrtdc':
                rbcp = StrictRbcp(ip, port, self.timeout)
            else:   # base-only board: its identity and SDS registers, nothing written
                rbcp = StrictRbcp(ip, port, self.timeout, reads=ROLE_READS[role], writes=())
            board = Board(rbcp)
            t0 = time.monotonic()
            if name not in self.identified and role != 'hrtdc':
                found = board.base(ROLES[role]['identity'], 4)
                if found != self.identities[name]:
                    raise BoardStopped(ip, 'IDENTITY_MISMATCH', f'{role} 0x{found:08x}')
                self.identified.add(name)
            if name not in self.identified:
                found = board.base(BASE_VERSION, 4)
                if found not in self.base_versions:
                    raise BoardStopped(ip, 'IDENTITY_MISMATCH', f'base 0x{found:08x}')
                for slot in slots:
                    found = board.mzn(slot, MZN_VERSION, 4)
                    if found not in self.mzn_versions:
                        raise BoardStopped(ip, 'IDENTITY_MISMATCH', f'{slot} 0x{found:08x}')
                self.identified.add(name)
            for fpga in fpgas:
                read = board.reader(fpga)
                status = read(BASE_STATUS if fpga == 'base' else MZN_STATUS, 1)
                count, raw = agreed_count(lambda: read(BASE_SEM_COUNT if fpga == 'base' else MZN_SEM_COUNT, 2))
                rows[fpga] = {'ok': True, 'status': status, 'count': count, 'count_reads': raw,
                              'watchdog': (status >> WATCHDOG_BIT) & 1, 'uncorrectable': (status >> URE_BIT) & 1}
            for row in rows.values():
                row['rbcp'] = rbcp.sent
                row['seconds'] = round(time.monotonic() - t0, 4)
            return rows
        except BoardStopped as stop:
            record = self._stop(name, stop, rbcp)
            return {f: {'ok': False, 'error': 'stopped:' + record['reason']} for f in fpgas}
        except OSError as error:   # the socket could not be made: nothing was sent
            return {f: {'ok': False, 'error': 'socket:' + type(error).__name__} for f in fpgas}
        finally:
            if rbcp:
                rbcp.close()

    def read_all(self, pool=None):
        start = time.monotonic()
        if pool:
            jobs = {name: pool.submit(self.read_board, name) for name in self.targets}
            readings = {name: job.result() for name, job in jobs.items()}
        else:
            readings = {name: self.read_board(name) for name in self.targets}
        self._update(readings)
        with self.lock:
            stopped = dict(self.stopped)
        now = time.time()
        return {'unix': now, 'time': datetime.datetime.fromtimestamp(now).astimezone().isoformat(timespec='seconds'),
                'seconds': round(time.monotonic() - start, 4), 'roles': dict(self.roles), 'boards': readings,
                'stopped': stopped}

    def _update(self, readings):
        with self.lock:
            for name, rows in readings.items():
                for fpga, row in rows.items():
                    state = self.state[name, fpga]
                    state.ok, state.error = row['ok'], row.get('error')
                    if not row['ok']:
                        continue
                    now = time.time()   # observation time; a change happened between the previous sample and now
                    row['interval_seconds'] = None if state.last_success is None else round(now - state.last_success, 1)
                    state.last_success = now
                    for alarm in ('watchdog', 'uncorrectable'):
                        before = None if state.status is None else (state.status >> (WATCHDOG_BIT if alarm == 'watchdog' else URE_BIT)) & 1
                        if row[alarm] and before != 1:
                            print(f'#W: sem: {name}/{fpga}: {alarm} alarm raised (status 0x{row["status"]:02x}). '
                                  'Nothing is done to the board; a reconfiguration is a human decision.', file=self.log, flush=True)
                        elif before == 1 and not row[alarm]:
                            print(f'#W: sem: {name}/{fpga}: {alarm} alarm cleared', file=self.log, flush=True)
                    state.status = row['status']
                    if row['count'] is None:
                        row['delta'] = None
                        continue
                    if state.count is None:
                        row['delta'] = None
                    else:
                        row['delta'], cleared = count_delta(state.count, row['count'])
                        if cleared:
                            row['cleared'] = True
                            state.clears += 1
                        state.total += row['delta']
                    state.count = row['count']

    def archive(self, record):
        path = self.archive_dir / ('amaneq-sem-' + datetime.datetime.fromtimestamp(record['unix']).strftime('%Y%m%d') + '.jsonl')
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a') as output:
            output.write(json.dumps(record, separators=(',', ':')) + '\n')
        return path

    def metrics(self, metric):
        prefix = 'e88_amaneq_sem_'
        out = [prefix + 'enabled 1', prefix + f'targets {len(self.state)}']
        with self.lock:
            for board, fpga in sorted(self.state):
                role = self.roles[board]
                out.append(metric(prefix + 'target_info', 1, board=board, fpga=fpga, role=role,
                                  kind=ROLES[role]['name'] if role in ROLES else 'Str-HRTDC'))
            for name in sorted(self.targets):
                out.append(metric(prefix + 'board_stopped', int(name in self.stopped), board=name))
            for (board, fpga), state in sorted(self.state.items()):
                labels = {'board': board, 'fpga': fpga}
                out.append(metric(prefix + 'read_ok', int(state.ok), **labels))
                if state.last_success is not None:
                    out.append(metric(prefix + 'sample_age_seconds', '%.1f' % max(0, time.time() - state.last_success), **labels))
                out.append(metric(prefix + 'corrections_total', state.total, **labels))
                out.append(metric(prefix + 'count_clears_total', state.clears, **labels))
                if state.count is not None:
                    out.append(metric(prefix + 'correction_count', state.count, **labels))
                if state.status is not None and state.ok:
                    out.append(metric(prefix + 'alarm', (state.status >> WATCHDOG_BIT) & 1, alarm='watchdog', **labels))
                    out.append(metric(prefix + 'alarm', (state.status >> URE_BIT) & 1, alarm='uncorrectable', **labels))
        return '\n'.join(out) + '\n'
