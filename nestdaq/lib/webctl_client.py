"""Small synchronous WebSocket client for the local daq-webctl text protocol."""
import base64
import hashlib
import http.client
import json
import secrets
import socket
import struct
import time


class Webctl:
    def __init__(self, address):
        self.address = address

    def __enter__(self):
        host, port = self.address.rsplit(':', 1)
        self.sock = socket.create_connection((host, int(port)), timeout=2)
        self.response = http.client.HTTPResponse(self.sock)
        try:
            key = base64.b64encode(secrets.token_bytes(16))
            request = (f'GET /daq-webctl HTTP/1.1\r\nHost: {self.address}\r\n'
                       'Connection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\n'
                       f'Sec-WebSocket-Key: {key.decode()}\r\n\r\n')
            self.sock.sendall(request.encode())
            self.response.begin()
            digest = hashlib.sha1(key + b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest()
            if (self.response.status != 101 or
                    self.response.getheader('Sec-WebSocket-Accept') != base64.b64encode(digest).decode()):
                raise OSError('Controller upgrade failed')
            # A synchronous hook can pause summaries. A separate thread checks
            # freshness before issuing any command, even while receive blocks.
            self.sock.settimeout(10)
            return self
        except Exception:
            self.response.close()
            self.sock.close()
            raise

    def __exit__(self, *_):
        try:
            self.frame(8, b'\x03\xe8')
        except OSError:
            pass
        self.response.close()
        self.sock.close()

    def frame(self, opcode, data):
        mask = secrets.token_bytes(4)
        n = len(data)
        length = bytes([128 + n]) if n < 126 else struct.pack('!BH', 254, n)
        self.sock.sendall(bytes([128 + opcode]) + length + mask +
                          bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def send(self, command, value, **fields):
        self.frame(1, json.dumps(dict(command=command, value=value, **fields)).encode())

    def receive(self):
        # Keep the HTTP parser's buffered bytes after the upgrade.
        def read(n):
            data = self.response.fp.read(n)
            if len(data) != n:
                raise OSError('WebSocket disconnected')
            return data

        data = bytearray()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            flags, size = read(2)
            opcode = flags & 15
            if flags & 112 or size & 128 or (opcode >= 8 and (size > 125 or not flags & 128)):
                raise OSError('Unexpected WebSocket frame')
            if size >= 126:
                size = int.from_bytes(read(2 if size == 126 else 8), 'big')
            if len(data) + size > 1048576:
                raise OSError('Controller message too large')
            chunk = read(size)
            if opcode == 9:
                self.frame(10, chunk)
                continue
            if opcode == 10:
                continue
            if opcode != (0 if data else 1):
                raise OSError('Controller closed or sent a non-text message')
            data.extend(chunk)
            if flags & 128:
                return data.decode()
        raise OSError('Controller message timed out')
