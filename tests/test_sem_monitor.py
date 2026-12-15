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
from fake_busbridge import FakeBusBridgeBoard, UPPER, LOWER  # noqa: E402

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


if __name__ == '__main__':
    unittest.main()
