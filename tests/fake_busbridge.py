"""A loopback SiTCP RBCP responder that behaves like a Str-HRTDC base FPGA with its bus bridge to two mezzanines, for tests.

RBCP (hul-common-lib): 8-byte header | ver | cmd (0x80 write, 0xc0 read) | id | length | address (big endian) |, then data.
The reply sets bit 3 of cmd. Address bits 31:28 are the module (3 = upper mezzanine bridge, 4 = lower), byte i of a
register is at address + (i << 16). Bridge registers: transmit (local 0x000, 4 bytes), receive (0x010), execute (0x100).
A bridge frame is | command | 16-bit address | data |, command 0x20 reads one byte of a mezzanine register into the
receive register, 0x10 writes one.

The mezzanine model has the free-running scaler: 0x8020 number of words, 0x8030 status (bit 0: FIFO empty),
reading 0x8010 latches the counters into the FIFO, 0x8100+k returns byte k of the first FIFO word and byte 3 removes it.
For the SEM tests, both FPGAs also have the BCT version (base 0xE010 + (i << 16), mezzanine 0xE010 + i), the SDS
status (0xC000) and the SEM correction count (base local 0x100, mezzanine 0xC0A0, 2 bytes). `carry_on_read` is a list
of increments; each read of the low byte takes the next one and adds it to the count right after (a carry between
the two byte reads). `silent` holds the modules
whose bridge execute is not answered (a mezzanine that does not respond); `buserr` holds base addresses answered with
a bus error. `log` lists every packet received as (command, address).
"""
import socket
import struct
import threading

UPPER, LOWER = 3, 4


class FakeMezzanine:
    def __init__(self, n=50):
        self.counters = [0] * n
        self.fifo = []
        self.writes = []      # (address, byte): must stay empty for a read-only client
        self.latches = 0
        self.version = 0x804c0209
        self.status = 0
        self.sem_count = 0
        self.carry_on_read = []

    def read(self, address):
        if address == 0x8020:
            return len(self.counters) & 0xff
        if address == 0x8030:
            return 1 if not self.fifo else 0
        if address == 0x8010:
            self.latches += 1
            self.fifo.extend(self.counters)
            return 0
        if 0x8100 <= address <= 0x8103:
            if not self.fifo:
                return 0xee
            k = address - 0x8100
            value = (self.fifo[0] >> (8 * k)) & 0xff
            if k == 3:
                self.fifo.pop(0)
            return value
        if 0xE010 <= address <= 0xE013:
            return (self.version >> (8 * (address - 0xE010))) & 0xff
        if address == 0xC000:
            return self.status
        if address in (0xC0A0, 0xC0A1):
            value = (self.sem_count >> (8 * (address - 0xC0A0))) & 0xff
            if address == 0xC0A0 and self.carry_on_read:
                self.sem_count = (self.sem_count + self.carry_on_read.pop(0)) & 0xffff
            return value
        return 0


class FakeBusBridgeBoard:
    def __init__(self, host='127.0.0.1', port=0, n=50):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host, port))
        self.port = self.sock.getsockname()[1]
        self.sock.settimeout(0.2)
        self.mezzanines = {UPPER: FakeMezzanine(n), LOWER: FakeMezzanine(n)}
        self.txd = {UPPER: [0] * 4, LOWER: [0] * 4}
        self.rxd = {UPPER: 0, LOWER: 0}
        self.packets = 0
        self.drop = set()      # packet numbers (1-based) to leave unanswered, to make the client resend
        self.version = 0xc480020a
        self.status = 0
        self.sem_count = 0
        self.silent = set()
        self.buserr = set()
        self.identity = None   # build-flavor word at 0x31600000 (receiver image); None: no such register
        self.log = []
        self.running = True
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _execute(self, module):
        frame = sum(b << (8 * i) for i, b in enumerate(self.txd[module]))
        command, address, data = frame >> 24, (frame >> 8) & 0xffff, frame & 0xff
        mezzanine = self.mezzanines[module]
        if command == 0x20:
            self.rxd[module] = mezzanine.read(address)
        elif command == 0x10:
            mezzanine.writes.append((address, data))

    def _serve(self):
        while self.running:
            try:
                packet, peer = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            self.packets += 1
            ver, cmd, pid, length, addr = struct.unpack('>BBBBI', packet[:8])
            self.log.append((cmd, addr))
            module, local, byte = addr >> 28, (addr >> 16) & 0xfff, (addr >> 16) & 0xf
            if module in self.silent and cmd == 0x80 and local == 0x100:
                continue
            if module in self.mezzanines:
                if cmd == 0x80 and local < 4:
                    self.txd[module][byte] = packet[8]
                elif cmd == 0x80 and local == 0x100:
                    self._execute(module)
            if self.packets in self.drop:
                continue
            data = b''
            flags = cmd | 0x08 | (0x01 if addr in self.buserr else 0)
            if cmd == 0xc0:
                value = self.rxd.get(module, 0) if module in self.mezzanines and local == 0x010 else self._base(module, local)
                data = bytes([value]) + bytes(max(0, length - 1))
            elif cmd == 0x80:
                data = packet[8:8 + length]
            self.sock.sendto(struct.pack('>BBBBI', ver, flags, pid, length, addr) + data, peer)

    def _base(self, module, local):
        if module == 0x3 and 0x160 <= local <= 0x163 and self.identity is not None:
            return (self.identity >> (8 * (local - 0x160))) & 0xff
        if module == 0xE and 0x010 <= local <= 0x013:
            return (self.version >> (8 * (local - 0x010))) & 0xff
        if module == 0xC and local == 0x000:
            return self.status
        if module == 0xC and local in (0x100, 0x101):
            return (self.sem_count >> (8 * (local - 0x100))) & 0xff
        return 0

    def close(self):
        self.running = False
        self.thread.join()
        self.sock.close()


class FakeBaseOnlyBoard(FakeBusBridgeBoard):
    """A board without mezzanines or bus bridge (B2TT receiver or MIKUMARI primary): the base FPGA registers only.
    `identity` is the receiver's build-flavor word (0x31600000); `version` the BCT version (0xE0100000)."""

    def __init__(self, identity=None, version=0xf1000209, host='127.0.0.1', port=0):
        super().__init__(host, port)
        self.mezzanines, self.txd, self.rxd = {}, {}, {}
        self.identity, self.version = identity, version
