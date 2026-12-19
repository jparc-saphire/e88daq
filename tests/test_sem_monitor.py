"""Tests of amaneq/monitor/sem_monitor.py against a loopback fake board (no hardware)."""
import importlib.util
import io
import pathlib
import socket
import struct
import sys
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'amaneq' / 'monitor'))
import sem_monitor as sem  # noqa: E402
from fake_busbridge import FakeBusBridgeBoard, FakeBaseOnlyBoard, UPPER, LOWER  # noqa: E402

EXEC_UP = 0x31000000


class StrictRbcpTest(unittest.TestCase):
    def setUp(self):
        self.board = FakeBusBridgeBoard()
        self.addCleanup(self.board.close)
        self.rbcp = sem.StrictRbcp('127.0.0.1', self.board.port, timeout=0.3)
        self.addCleanup(self.rbcp.close)

    def test_refused_addresses_send_nothing(self):
        refused = [(self.rbcp.read, 0xE0000000), (self.rbcp.read, 0x80100000), (self.rbcp.read, 0xC0A00000),
                   (lambda a: self.rbcp.write(a, 1), 0xE0000000), (lambda a: self.rbcp.write(a, 1), 0xC2000000),
                   (lambda a: self.rbcp.write(a, 1), 0xC0F00000), (lambda a: self.rbcp.write(a, 1), EXEC_UP)]
        for call, address in refused:
            with self.assertRaises(sem.Refused):
                call(address)
        board = sem.Board(self.rbcp)
        for mzn in (0x8000, 0x8010, 0xC0B0, 0xC0D0, 0xE000, 0xE020, 0xC010):
            with self.assertRaises(sem.Refused):
                board.bridge_byte('up', mzn)
        self.assertEqual(self.board.log, [])
        self.assertEqual(self.rbcp.sent, 0)

    def test_no_bridge_write_command_can_be_built(self):
        board = sem.Board(self.rbcp)
        board.mzn('up', sem.MZN_SEM_COUNT, 2)
        board.mzn('low', sem.MZN_VERSION, 4)
        self.assertEqual(self.board.txd[UPPER][3], 0x20)        # command byte of the last frame
        self.assertEqual(self.board.mezzanines[UPPER].writes, [])
        self.assertEqual(self.board.mezzanines[LOWER].writes, [])
        self.assertFalse(hasattr(sem.Board, 'bridge_write'))

    def test_bus_error_stops_without_retry(self):
        self.board.buserr.add(sem.BASE_STATUS)
        with self.assertRaises(sem.BoardStopped) as stop:
            self.rbcp.read(sem.BASE_STATUS)
        self.assertEqual(stop.exception.reason, 'BUSERR')
        self.assertEqual(len(self.board.log), 1)

    def test_timeout_stops_without_retry(self):
        self.board.drop.add(1)
        with self.assertRaises(sem.BoardStopped) as stop:
            self.rbcp.read(sem.BASE_STATUS)
        self.assertEqual(stop.exception.reason, 'TIMEOUT')
        self.assertEqual(len(self.board.log), 1)

    def test_mismatched_and_short_replies_stop(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(('127.0.0.1', 0))
        self.addCleanup(server.close)

        def answer(make):
            packet, peer = server.recvfrom(64)
            server.sendto(make(packet), peer)
        cases = {'BAD_REPLY': lambda p: struct.pack('>BBBBI', 0xFF, 0xC8, (p[2] + 1) & 0xff, 1, sem.BASE_STATUS) + b'\0',
                 'SHORT_REPLY': lambda p: struct.pack('>BBBBI', 0xFF, 0xC8, p[2], 1, sem.BASE_STATUS),
                 'NO_ACK': lambda p: struct.pack('>BBBBI', 0xFF, 0xC0, p[2], 1, sem.BASE_STATUS) + b'\0'}
        for reason, make in cases.items():
            client = sem.StrictRbcp('127.0.0.1', server.getsockname()[1], timeout=0.5)
            thread = threading.Thread(target=answer, args=(make,))
            thread.start()
            with self.assertRaises(sem.BoardStopped) as stop:
                client.read(sem.BASE_STATUS)
            thread.join()
            client.close()
            self.assertEqual(stop.exception.reason, reason)


BOARDS = {'a': ('127.0.0.1', ['up', 'low'])}


class SemMonitorTest(unittest.TestCase):
    def setUp(self):
        self.board = FakeBusBridgeBoard()
        self.addCleanup(self.board.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = io.StringIO()
        self.cfg = {'archive_dir': self.tmp.name, 'rbcp_port': self.board.port,
                    'sem': {'boards': {'a': ['up', 'low']}, 'expected_base_version': '0xc480020a',
                            'expected_mezzanine_version': 0x804c0209, 'rbcp_timeout_seconds': 0.3}}

    def monitor(self):
        return sem.SemMonitor(self.cfg, BOARDS, log=self.log)

    def test_reads_counts_status_and_deltas_without_writing_mezzanines(self):
        self.board.sem_count = 7
        self.board.mezzanines[UPPER].sem_count = 0xfffe
        self.board.mezzanines[LOWER].status = 0x20
        m = self.monitor()
        first = m.read_all()['boards']['a']
        self.assertEqual({f: r['count'] for f, r in first.items()}, {'base': 7, 'up': 0xfffe, 'low': 0})
        self.assertEqual(first['low']['uncorrectable'], 1)
        self.assertIn('uncorrectable alarm raised', self.log.getvalue())
        self.board.mezzanines[UPPER].sem_count = 3          # wrapped: 0xfffe -> 3 is 5 corrections
        self.board.sem_count = 9
        second = m.read_all()['boards']['a']
        self.assertEqual(second['up']['delta'], 5)
        self.assertEqual(second['base']['delta'], 2)
        self.assertEqual(self.log.getvalue().count('alarm raised'), 1)   # a held alarm is reported once
        text = m.metrics(lambda n, v, **l: n + str(sorted(l.items())) + ' ' + str(v))
        self.assertIn("e88_amaneq_sem_corrections_total[('board', 'a'), ('fpga', 'up')] 5", text)
        self.assertIn("e88_amaneq_sem_alarm[('alarm', 'uncorrectable'), ('board', 'a'), ('fpga', 'low')] 1", text)
        self.assertEqual(self.board.mezzanines[UPPER].writes + self.board.mezzanines[LOWER].writes, [])
        written = {addr for cmd, addr in self.board.log if cmd == 0x80}
        self.assertTrue(written <= sem.ALLOWED_WRITES)
        self.assertEqual(m.archive(m.read_all()).name[:11], 'amaneq-sem-')

    def test_count_delta_tells_clear_from_wrap(self):
        self.assertEqual(sem.count_delta(1, 1), (0, False))
        self.assertEqual(sem.count_delta(2, 5), (3, False))
        self.assertEqual(sem.count_delta(0xfffe, 3), (5, False))      # wrapped from a high count
        self.assertEqual(sem.count_delta(1, 0), (0, True))            # reconfigured: cleared, no correction
        self.assertEqual(sem.count_delta(2, 1), (1, True))            # cleared, then one correction
        self.assertEqual(sem.count_delta(0x7fff, 0), (0, True))
        self.assertEqual(sem.count_delta(0x8000, 0), (0x8000, False))

    def test_cleared_count_is_not_counted_as_a_wrap(self):
        self.board.sem_count = 2
        m = self.monitor()
        m.read_all()
        self.board.sem_count = 0                                       # the base FPGA was reconfigured
        row = m.read_all()['boards']['a']['base']
        self.assertEqual((row['delta'], row.get('cleared')), (0, True))
        self.board.sem_count = 1
        row = m.read_all()['boards']['a']['base']
        self.assertEqual((row['delta'], row.get('cleared')), (1, None))
        text = m.metrics(lambda n, v, **l: n + str(sorted(l.items())) + ' ' + str(v))
        self.assertIn("e88_amaneq_sem_corrections_total[('board', 'a'), ('fpga', 'base')] 1", text)
        self.assertIn("e88_amaneq_sem_count_clears_total[('board', 'a'), ('fpga', 'base')] 1", text)

    def test_torn_count_takes_agreeing_pair(self):
        mzn = self.board.mezzanines[UPPER]
        mzn.sem_count, mzn.carry_on_read = 0x00ff, [1]        # the first read sees 0x01ff (low 0xff, high after the carry)
        m = self.monitor()
        row = m.read_all()['boards']['a']['up']
        self.assertEqual(row['count_reads'][0], 0x01ff)
        self.assertEqual(row['count'], 0x0100)
        self.assertEqual(row['count_reads'], [0x01ff, 0x0100, 0x0100])
        mzn.carry_on_read = [0x0101] * 3                        # every read differs: no agreement
        self.assertIsNone(m.read_all()['boards']['a']['up']['count'])

    def test_unanswered_bridge_stops_the_board_for_good(self):
        m = self.monitor()
        m.read_all()
        self.board.silent.add(LOWER)
        rows = m.read_all()['boards']['a']
        self.assertEqual(rows['low']['error'], 'stopped:BRIDGE_EXEC_TIMEOUT')
        sent = len(self.board.log)
        self.assertEqual(m.read_all()['boards']['a']['base']['error'], 'board_stopped')
        self.assertEqual(len(self.board.log), sent)
        self.assertTrue((pathlib.Path(self.tmp.name) / 'sem-stopped' / 'a.json').exists())
        again = self.monitor()                                  # a restarted monitor keeps away too
        again.read_all()
        self.assertEqual(len(self.board.log), sent)
        self.assertIn('not accessed', self.log.getvalue())

    def test_identity_mismatch_stops_before_sem_reads(self):
        self.board.mezzanines[LOWER].version = 0x804c0208
        m = self.monitor()
        self.assertEqual(m.read_all()['boards']['a']['up']['error'], 'stopped:IDENTITY_MISMATCH')
        sem_reads = [a for c, a in self.board.log if c == 0xC0 and a in (sem.BASE_STATUS, sem.BASE_SEM_COUNT)]
        self.assertEqual(sem_reads, [])
        self.assertIn('0x804c0208', (pathlib.Path(self.tmp.name) / 'sem-stopped' / 'a.json').read_text())

    def test_list_of_accepted_mezzanine_versions(self):
        self.board.mezzanines[LOWER].version = 0x804d0209
        self.cfg['sem']['expected_mezzanine_version'] = ['0x804c0209', 0x804d0209]
        self.assertTrue(all(r['ok'] for r in self.monitor().read_all()['boards']['a'].values()))
        self.cfg['sem']['expected_mezzanine_version'] = []
        with self.assertRaises(ValueError):
            self.monitor()

    def test_base_identity_mismatch(self):
        self.board.version = 0xc4800209
        self.assertEqual(self.monitor().read_all()['boards']['a']['base']['error'], 'stopped:IDENTITY_MISMATCH')

    def test_configuration_is_checked_before_any_access(self):
        bad = [('boards', {'b': ['up']}), ('boards', {'a': ['up', 'up']}), ('boards', {}),
               ('expected_base_version', 'UNBOUND'), ('rbcp_timeout_seconds', 5), ('every_cycles', 0)]
        for key, value in bad:
            cfg = {**self.cfg, 'sem': {**self.cfg['sem'], key: value}}
            with self.assertRaises((ValueError, TypeError)):
                sem.SemMonitor(cfg, {'a': ('127.0.0.1', ['up'])}, log=self.log)
        self.assertEqual(self.board.log, [])


HRTDC = [f'hrtdc{n}' for n in range(30, 37)]
MANIFEST = """data_sources:
  receiver: {endpoint: 127.0.0.1}
%s
timing_root: {endpoint: 127.0.0.1}
operational_control:
  boards:
    root: {role: root, identity_address: 0xe0100000, identity_value: 0xf1000209}
    receiver: {role: receiver, identity_address: 0x31600000, identity_value: 0x00020006}
%s
""" % ('\n'.join(f'  {b}: {{endpoint: 127.0.0.1}}' for b in HRTDC),
       '\n'.join(f'    {b}: {{role: hrtdc, identity_address: 0xe0100000, identity_value: 0xc480020a}}' for b in HRTDC))
RECEIVER = {'role': 'receiver', 'expected_identity': '0x00020006'}
ROOT_ENTRY = {'role': 'root', 'expected_identity': 0xf1000209}


class BaseOnlySemTest(unittest.TestCase):
    """B2TT receiver and MIKUMARI primary: base FPGA only, identity by role, nothing written, no bus bridge."""

    def setUp(self):
        self.hrtdc = {}
        for name in HRTDC:
            board = FakeBusBridgeBoard()
            self.addCleanup(board.close)
            for mzn in board.mezzanines.values():
                mzn.version = 0x804d0209
            self.hrtdc[name] = board
        self.receiver = FakeBaseOnlyBoard(identity=0x00020006, version=0x60c4020a)
        self.root = FakeBaseOnlyBoard(version=0xf1000209)
        self.addCleanup(self.receiver.close)
        self.addCleanup(self.root.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.manifest = pathlib.Path(self.tmp.name) / 'setup.yaml'
        self.manifest.write_text(MANIFEST)
        self.log = io.StringIO()
        self.boards = {name: ('127.0.0.1', ['up', 'low']) for name in HRTDC}
        self.ports = {name: board.port for name, board in self.hrtdc.items()}
        self.ports.update(receiver=self.receiver.port, root=self.root.port)

    def cfg(self, base_only=None):
        sem_cfg = {'boards': {name: ['up', 'low'] for name in HRTDC}, 'expected_base_version': 0xc480020a,
                   'expected_mezzanine_version': [0x804c0209, 0x804d0209], 'rbcp_timeout_seconds': 0.3}
        if base_only is not None:
            sem_cfg['base_only'] = base_only
        return {'archive_dir': self.tmp.name, 'manifest': str(self.manifest), 'sem': sem_cfg}

    def monitor(self, base_only=None):
        return sem.SemMonitor(self.cfg(base_only), self.boards, log=self.log, ports=self.ports)

    def assert_read_only(self, board, role):
        self.assertTrue(board.log)
        self.assertEqual({cmd for cmd, _ in board.log}, {0xC0})                       # no write at all
        self.assertTrue({addr for _, addr in board.log} <= sem.ROLE_READS[role])
        self.assertFalse([a for _, a in board.log if a >> 28 in (3, 4) and a not in sem.ROLE_READS['receiver']])

    def test_21_22_23_fpgas(self):
        for base_only, n in ((None, 21), ({'receiver': RECEIVER}, 22), ({'receiver': RECEIVER, 'root': ROOT_ENTRY}, 23)):
            m = self.monitor(base_only)
            record = m.read_all()
            rows = [row for fpgas in record['boards'].values() for row in fpgas.values()]
            self.assertEqual((len(rows), all(r['ok'] for r in rows)), (n, True))
            text = m.metrics(sem_metric)
            self.assertIn(f'e88_amaneq_sem_targets {n}', text)
            self.assertEqual(text.count('e88_amaneq_sem_read_ok{'), n)
        self.assertEqual(record['roles']['receiver'], 'receiver')
        self.assertEqual(record['roles']['root'], 'root')
        self.assertIn('+', record['time'][19:] + '+')                                   # local time with its offset
        self.assertIn('e88_amaneq_sem_target_info{board="receiver",fpga="base",kind="B2TT Receiver",role="receiver"} 1', text)
        self.assertIn('e88_amaneq_sem_target_info{board="root",fpga="base",kind="MIKUMARI Primary",role="root"} 1', text)
        self.assertIn('e88_amaneq_sem_target_info{board="hrtdc30",fpga="up",kind="Str-HRTDC",role="hrtdc"} 1', text)
        self.assert_read_only(self.receiver, 'receiver')
        self.assert_read_only(self.root, 'root')
        self.assertNotIn(sem.BASE_VERSION, {a for _, a in self.receiver.log})             # receiver: flavor word only
        self.assertNotIn(sem.RECEIVER_IDENTITY, {a for _, a in self.root.log})

    def test_counts_clears_wraps_and_alarms(self):
        both = {'receiver': RECEIVER, 'root': ROOT_ENTRY}
        self.receiver.sem_count, self.root.sem_count = 5, 0xfffe
        m = self.monitor(both)
        first = m.read_all()['boards']
        self.assertEqual((first['receiver']['base']['delta'], first['receiver']['base']['interval_seconds']), (None, None))
        self.receiver.sem_count, self.root.sem_count = 1, 2          # receiver reconfigured (+1 after); root wrapped (+4)
        self.receiver.status, self.root.status = 0x20, 0x10          # URE on the receiver, watchdog on the root
        second = m.read_all()['boards']
        self.assertEqual((second['receiver']['base']['delta'], second['receiver']['base'].get('cleared')), (1, True))
        self.assertEqual((second['root']['base']['delta'], second['root']['base'].get('cleared')), (4, None))
        self.assertIsNotNone(second['root']['base']['interval_seconds'])
        self.assertEqual((second['receiver']['base']['uncorrectable'], second['root']['base']['watchdog']), (1, 1))
        text = m.metrics(sem_metric)
        self.assertIn('e88_amaneq_sem_alarm{alarm="uncorrectable",board="receiver",fpga="base"} 1', text)
        self.assertIn('e88_amaneq_sem_alarm{alarm="watchdog",board="root",fpga="base"} 1', text)
        self.assertIn('e88_amaneq_sem_corrections_total{board="receiver",fpga="base"} 1', text)
        self.assertIn('e88_amaneq_sem_count_clears_total{board="receiver",fpga="base"} 1', text)
        self.assertIn('e88_amaneq_sem_corrections_total{board="root",fpga="base"} 4', text)
        self.assertIn('receiver/base: uncorrectable alarm raised', self.log.getvalue())
        self.assert_read_only(self.receiver, 'receiver')
        self.assert_read_only(self.root, 'root')

    def test_one_failing_board_does_not_stop_the_others(self):
        both = {'receiver': RECEIVER, 'root': ROOT_ENTRY}
        cases = [('receiver', lambda b: setattr(b, 'identity', 0x00020003), 'stopped:IDENTITY_MISMATCH'),
                 ('root', lambda b: setattr(b, 'version', 0xc480020a), 'stopped:IDENTITY_MISMATCH'),
                 ('root', lambda b: b.drop.update(range(b.packets + 1, b.packets + 100)), 'stopped:TIMEOUT'),
                 ('receiver', lambda b: b.buserr.add(sem.BASE_STATUS), 'stopped:BUSERR')]
        for name, spoil, error in cases:
            with self.subTest(name=name, error=error):
                for path in (pathlib.Path(self.tmp.name) / 'sem-stopped').glob('*.json'):
                    path.unlink()
                for fake, identity, version in ((self.receiver, 0x00020006, 0x60c4020a), (self.root, None, 0xf1000209)):
                    fake.identity, fake.version = identity, version
                    fake.drop.clear()
                    fake.buserr.clear()
                board = getattr(self, name)
                spoil(board)
                m = self.monitor(both)
                record = m.read_all()
                self.assertEqual(record['boards'][name]['base']['error'], error)
                others = [r for b, fpgas in record['boards'].items() if b != name for r in fpgas.values()]
                self.assertEqual((len(others), all(r['ok'] for r in others)), (22, True))
                if error == 'stopped:IDENTITY_MISMATCH':
                    self.assertFalse({sem.BASE_STATUS, sem.BASE_SEM_COUNT} & {a for _, a in board.log[-4:]})
                sent = len(board.log)
                again = self.monitor(both)                               # a restarted monitor keeps away too
                self.assertEqual(again.read_all()['boards'][name]['base']['error'], 'board_stopped')
                self.assertEqual(len(board.log), sent)
                self.assertIn(name, again.stopped_boards())
                self.assertNotIn(f'e88_amaneq_sem_alarm{{alarm="uncorrectable",board="{name}"', again.metrics(sem_metric))
                self.assertIn(f'e88_amaneq_sem_board_stopped{{board="{name}"}} 1', again.metrics(sem_metric))

    def test_configuration_is_checked_before_any_access(self):
        bad = [{'hrtdc30': RECEIVER},                                        # already an HR-TDC target
               {'receiver': {**RECEIVER, 'slots': ['up']}},                   # no mezzanine on a base-only board
               {'receiver': {'role': 'receiver'}},                            # identity missing
               {'receiver': {'role': 'radmon', 'expected_identity': 1}},      # unknown role
               {'receiver': ROOT_ENTRY},                                      # role differs from the manifest
               {'root': {'role': 'root', 'expected_identity': 0xf1000208}},   # identity differs from the manifest
               {'unknown': RECEIVER},                                         # not in the manifest
               ['receiver']]
        for base_only in bad:
            with self.subTest(base_only=base_only):
                with self.assertRaises((ValueError, TypeError)):
                    self.monitor(base_only)
        self.ports['receiver'] = self.hrtdc['hrtdc30'].port                  # same endpoint as an HR-TDC board
        with self.assertRaises(ValueError):
            self.monitor({'receiver': RECEIVER})
        sent = [b.log for b in [*self.hrtdc.values(), self.receiver, self.root]]
        self.assertEqual(sent, [[]] * 9)

    def test_bridge_cannot_be_reached_on_a_base_only_board(self):
        rbcp = sem.StrictRbcp('127.0.0.1', self.receiver.port, timeout=0.3, reads=sem.ROLE_READS['receiver'], writes=())
        self.addCleanup(rbcp.close)
        board = sem.Board(rbcp)
        for call in (lambda: board.bridge_byte('up', sem.MZN_STATUS), lambda: board.base(sem.BASE_VERSION, 4),
                     lambda: rbcp.read(0x30100000), lambda: rbcp.write(0xC2000000, 0)):
            with self.assertRaises(sem.Refused):
                call()
        self.assertEqual(self.receiver.log, [])


def sem_metric(metric_name, value, **labels):
    text = ','.join(f'{k}="{v}"' for k, v in sorted(labels.items()))
    return f"{metric_name}{{{text}}} {value}" if text else f"{metric_name} {value}"


class CollectorSemTest(unittest.TestCase):
    """The SEM read runs inside the scaler cycle, under its board-access lock."""

    def test_lock_busy_skips_sem(self):
        spec = importlib.util.spec_from_file_location('amaneq_monitor', ROOT / 'amaneq' / 'monitor' / 'amaneq-monitor.py')
        mon = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mon)
        board = FakeBusBridgeBoard()
        self.addCleanup(board.close)
        with tempfile.TemporaryDirectory() as tmp:
            reader = pathlib.Path(tmp) / 'reader'
            reader.write_text('#!/bin/sh\nexit 0\n')
            reader.chmod(0o755)
            cfg = {'reader': str(reader), 'lock': str(pathlib.Path(tmp) / 'lock'), 'archive_dir': tmp,
                   'manifest': str(reader), 'mezzanines': str(reader), 'rbcp_port': board.port,
                   'reader_timeout_seconds': 2, 'period_seconds': 4, 'heartbeat_seconds': 2 ** 16 / 125e6, 'max_interval_seconds': 100,
                   'sem': {'boards': {'a': ['up']}, 'expected_base_version': 0xc480020a,
                           'expected_mezzanine_version': 0x804c0209, 'every_cycles': 2}}
            monitor = mon.Monitor(cfg, {'a': ('127.0.0.1', ['up'])})
            monitor.sem.log = io.StringIO()
            self.assertIsNotNone(monitor.cycle(0)['sem'])
            self.assertIsNone(monitor.cycle(1)['sem'])
            self.assertIn('e88_amaneq_sem_read_ok{board="a",fpga="up"} 1', monitor.metrics())
            sent = len(board.log)
            import fcntl
            with open(cfg['lock'], 'a+') as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                self.assertEqual(monitor.cycle(2)['skipped'], 'lock_busy')
            self.assertEqual(len(board.log), sent)

    def test_stopped_board_is_skipped_by_scaler_and_board_health(self):
        spec = importlib.util.spec_from_file_location('amaneq_monitor', ROOT / 'amaneq' / 'monitor' / 'amaneq-monitor.py')
        mon = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mon)
        board = FakeBusBridgeBoard()
        self.addCleanup(board.close)
        with tempfile.TemporaryDirectory() as tmp:
            calls = pathlib.Path(tmp) / 'calls'
            reader = pathlib.Path(tmp) / 'reader'
            reader.write_text(f'#!/bin/sh\necho "$1 $2" >> {calls}\nexit 0\n')
            reader.chmod(0o755)
            manifest = pathlib.Path(tmp) / 'manifest'
            manifest.write_text('data_sources:\n  a: {endpoint: 127.0.0.1}\n')
            cfg = {'reader': str(reader), 'lock': str(pathlib.Path(tmp) / 'lock'), 'archive_dir': tmp,
                   'manifest': str(manifest), 'mezzanines': str(reader), 'rbcp_port': board.port,
                   'reader_timeout_seconds': 2, 'period_seconds': 4, 'heartbeat_seconds': 2 ** 16 / 125e6,
                   'max_interval_seconds': 100,
                   'board_health': {'boards': ['a'], 'reader': str(reader)},
                   'sem': {'boards': {'a': ['up']}, 'expected_base_version': 0xc480020a,
                           'expected_mezzanine_version': 0x804c0209}}
            monitor = mon.Monitor(cfg, {'a': ('127.0.0.1', ['up'])})
            monitor.sem.log = io.StringIO()
            monitor.cycle(0)
            self.assertEqual(calls.read_text().count('127.0.0.1 up'), 1)
            board.silent.add(UPPER)
            self.assertEqual(monitor.cycle(1)['sem']['boards']['a']['up']['error'], 'stopped:BRIDGE_EXEC_TIMEOUT')
            self.assertEqual(calls.read_text().count('127.0.0.1 up'), 2)        # the scaler ran before the SEM read
            sent = len(board.log)
            record = monitor.cycle(2)
            self.assertEqual(record['boards']['a']['up']['error'], 'board_stopped')
            self.assertEqual(calls.read_text().count('127.0.0.1 up'), 2)        # the scaler reader was not started
            self.assertEqual(monitor.board_health.cycle()['boards']['a']['base']['error'], 'board_stopped')
            self.assertNotIn('base', calls.read_text())                         # nor the board-health reader
            self.assertEqual(len(board.log), sent)

    def test_base_only_board_in_the_collector(self):
        spec = importlib.util.spec_from_file_location('amaneq_monitor', ROOT / 'amaneq' / 'monitor' / 'amaneq-monitor.py')
        mon = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mon)
        board = FakeBusBridgeBoard()
        self.addCleanup(board.close)
        root = FakeBaseOnlyBoard(host='127.0.0.3', port=board.port)     # same RBCP port, another loopback address
        self.addCleanup(root.close)
        with tempfile.TemporaryDirectory() as tmp:
            calls = pathlib.Path(tmp) / 'calls'
            reader = pathlib.Path(tmp) / 'reader'
            reader.write_text(f'#!/bin/sh\necho "$1 $2" >> {calls}\nexit 0\n')
            reader.chmod(0o755)
            manifest = pathlib.Path(tmp) / 'manifest'
            manifest.write_text('data_sources:\n  a: {endpoint: 127.0.0.1}\ntiming_root: {endpoint: 127.0.0.3}\n'
                                'operational_control:\n  boards:\n'
                                '    root: {role: root, identity_address: 0xe0100000, identity_value: 0xf1000209}\n')
            cfg = {'reader': str(reader), 'lock': str(pathlib.Path(tmp) / 'lock'), 'archive_dir': tmp,
                   'manifest': str(manifest), 'mezzanines': str(reader), 'rbcp_port': board.port,
                   'reader_timeout_seconds': 2, 'period_seconds': 4, 'heartbeat_seconds': 2 ** 16 / 125e6,
                   'max_interval_seconds': 100,
                   'board_health': {'boards': ['a', 'root'], 'reader': str(reader)},
                   'sem': {'boards': {'a': ['up']}, 'expected_base_version': 0xc480020a,
                           'expected_mezzanine_version': 0x804c0209,
                           'base_only': {'root': {'role': 'root', 'expected_identity': 0xf1000209}}}}
            monitor = mon.Monitor(cfg, {'a': ('127.0.0.1', ['up'])})
            monitor.sem.log = io.StringIO()
            record = monitor.cycle(0)
            self.assertTrue(record['sem']['boards']['root']['base']['ok'])
            self.assertEqual(set(record['boards']), {'a'})                       # no scaler read of the root
            self.assertIn('e88_amaneq_sem_targets 3', monitor.metrics())
            root.version = 0x12345678
            monitor.sem.identified.discard('root')                               # as after a restart
            self.assertEqual(monitor.cycle(1)['sem']['boards']['root']['base']['error'], 'stopped:IDENTITY_MISMATCH')
            health = monitor.board_health.cycle()['boards']
            self.assertEqual(health['root']['base']['error'], 'board_stopped')
            self.assertNotIn('127.0.0.3', calls.read_text())                      # board health kept away from it
            self.assertEqual({c for c, _ in root.log}, {0xC0})


if __name__ == '__main__':
    unittest.main()
