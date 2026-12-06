"""XADC polling on loopback only, including bridge selectors and stale-value removal."""
import importlib.util
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'amaneq/monitor'))
from board_health import BoardHealth


class FakeXadc:
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(('127.0.0.1', 0)); self.port = self.sock.getsockname()[1]
        self.sock.settimeout(.1); self.running = True
        self.txd = {3: [0]*4, 4: [0]*4}; self.rxd = {3: 0, 4: 0}
        self.selector = {0: 0, 3: 0, 4: 0}; self.writes = []
        self.thread = threading.Thread(target=self.run); self.thread.start()

    def raw(self, module):
        return {0: 0xA000, 1: 0x5550, 2: 0x9990}[self.selector[module]]

    def run(self):
        while self.running:
            try: packet, peer = self.sock.recvfrom(4096)
            except socket.timeout: continue
            ver, cmd, seq, length, addr = struct.unpack('>BBBBI', packet[:8]); module = addr >> 28
            data = packet[8:]
            if cmd == 0x80:
                self.writes.append(addr)
                if module in (3, 4):
                    local = (addr >> 16) & 0xfff
                    if local < 4: self.txd[module][local] = data[0]
                    if local == 0x100:
                        frame = sum(b << (8*i) for i,b in enumerate(self.txd[module]))
                        command, reg, byte = frame >> 24, (frame >> 8) & 65535, frame & 255
                        if command == 0x10:
                            self.writes.append(reg)
                            if reg == 0xC020: self.selector[module] = byte
                        elif command == 0x20:
                            self.rxd[module] = ((self.raw(module) >> (8*(reg-0xC040))) & 255) if reg in (0xC040,0xC041) else 2
                elif addr == 0xC0200000: self.selector[0] = data[0]
            else:
                if length != 1:
                    data = bytes([0xee] * length)
                    self.sock.sendto(struct.pack('>BBBBI', ver, cmd|8, seq, length, addr)+data,peer)
                    continue
                if module in (3,4): data = bytes([self.rxd[module]])
                elif addr in (0xC0400000,0xC0410000): data = bytes([(self.raw(0) >> (8 * ((addr >> 16) & 1))) & 255])
                else: data = bytes([2])
            self.sock.sendto(struct.pack('>BBBBI', ver, cmd|8, seq, length, addr)+data,peer)

    def close(self):
        self.running = False; self.thread.join(); self.sock.close()


@unittest.skipUnless(os.environ.get('AMQ_BOARD_HEALTH'), 'set AMQ_BOARD_HEALTH to test the built reader')
class ReaderTest(unittest.TestCase):
    def test_base_and_both_mezzanines_use_only_drp_read_controls(self):
        fake = FakeXadc()
        try:
            p = subprocess.run([os.environ['AMQ_BOARD_HEALTH'],'127.0.0.1','base,up,low',str(fake.port)],capture_output=True,text=True,timeout=5)
            self.assertEqual(p.returncode,0,p.stderr)
            rows = {x['fpga']:x for x in map(json.loads,p.stdout.splitlines())}
            self.assertEqual(set(rows),{'base','up','low'})
            self.assertTrue(all(x['ok'] for x in rows.values()))
            self.assertAlmostEqual(rows['base']['temperature_celsius'],41.834375,places=4)
            self.assertAlmostEqual(rows['base']['voltages']['vccint'],.99975586,places=5)
            self.assertEqual(rows['up']['voltages'],{})
            self.assertEqual(rows['low']['voltages'],{})
            allowed={0xC0100000,0xC0200000,0xC0F00000,0xC010,0xC020,0xC050}
            for address in fake.writes:
                if address >> 28 not in (3,4): self.assertIn(address,allowed)
        finally: fake.close()


class PollerTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup); d=Path(self.tmp.name)
        (d/'manifest').write_text('data_sources:\n  a: {endpoint: 127.0.0.1}\n')
        reader=d/'reader'; reader.write_text('#!/bin/sh\n'); reader.chmod(0o755)
        self.cfg={'manifest':str(d/'manifest'),'lock':str(d/'lock'),'archive_dir':str(d/'archive'),
                  'board_health':{'boards':['a'],'reader':str(reader)}}
        self.health=BoardHealth(self.cfg,{'a':('127.0.0.1',['up','low'])})

    def test_failure_removes_values_but_retains_age_and_health(self):
        row={'ok':True,'temperature_celsius':75,'voltages':{'vccint':1,'vccaux':1.8},'status':2}
        def metric(name,value,**labels): return name+' '+str(value)
        with patch.object(self.health,'read',return_value={'base':row,'up':{**row,'voltages':{}},'low':{**row,'voltages':{}}}): self.health.cycle()
        self.assertIn('temperature_celsius 75',self.health.metrics(metric))
        with patch.object(self.health,'read',return_value={x:{'ok':False,'error':'timeout'} for x in ('base','up','low')}): self.health.cycle()
        text=self.health.metrics(metric);self.assertNotIn('temperature_celsius',text);self.assertIn('read_ok 0',text);self.assertIn('sample_age_seconds',text)

    def test_shared_lock_skips_all_hardware_calls(self):
        import fcntl
        with open(self.cfg['lock'],'a+') as held:
            fcntl.flock(held,fcntl.LOCK_EX)
            with patch.object(self.health,'read') as read:
                self.assertEqual(self.health.cycle()['result'],'lock_busy');read.assert_not_called()

    def test_busy_thread_does_not_release_process_posix_lock(self):
        from board_lock import board_access_lock
        with board_access_lock(self.cfg['lock']):
            thread=threading.Thread(target=self.health.cycle)
            thread.start();thread.join(timeout=3);self.assertFalse(thread.is_alive())
            code = ('import fcntl,sys; f=open(sys.argv[1], "a+"); '
                    'fcntl.lockf(f,fcntl.LOCK_EX|fcntl.LOCK_NB)')
            probe=subprocess.run([sys.executable,'-c',code,self.cfg['lock']],capture_output=True,text=True)
            self.assertNotEqual(probe.returncode,0)
            self.assertIn('BlockingIOError',probe.stderr)
        self.assertTrue(all(not row['ok'] for row in self.health.rows.values()))

    def test_malformed_reader_and_invalid_settings(self):
        with patch('board_health.subprocess.run',return_value=type('P',(),{'returncode':0,'stdout':'{}\n'})()):
            self.assertFalse(self.health.read('127.0.0.1',['base'])['base']['ok'])
        self.cfg['board_health']['reader_timeout_seconds']=float('nan')
        with self.assertRaises(ValueError): BoardHealth(self.cfg,{})


if __name__=='__main__': unittest.main()
