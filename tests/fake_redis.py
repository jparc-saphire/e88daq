"""A tiny Redis stand-in for tests over RESP on 127.0.0.1: GET, SET, SELECT, KEYS (prefix*), TYPE, HSET, HGETALL.

data is database 0 (bytes keys, bytes values); dbs[n] are the other databases; a hash is a dict of bytes."""
import socketserver
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'nestdaq/lib'))
import redis_lite  # noqa: E402


class FakeRedis:
    def __init__(self):
        self.dbs = {0: {}, 1: {}, 2: {}}
        self.data = self.dbs[0]
        dbs = self.dbs

        def bulk(v):
            return b'$%d\r\n%s\r\n' % (len(v), v)

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                db = 0
                while True:
                    try:
                        args = redis_lite.decode(self.rfile)
                    except redis_lite.RedisError:
                        return
                    store = dbs[db]
                    cmd = args[0].upper()
                    if cmd == b'SELECT':
                        db = int(args[1])
                        self.wfile.write(b'+OK\r\n')
                    elif cmd == b'SET':
                        store[args[1]] = args[2]
                        self.wfile.write(b'+OK\r\n')
                    elif cmd == b'GET':
                        v = store.get(args[1])
                        self.wfile.write(b'$-1\r\n' if not isinstance(v, bytes) else bulk(v))
                    elif cmd == b'KEYS':
                        prefix = args[1].rstrip(b'*')
                        keys = [k for k in store if k.startswith(prefix)]
                        self.wfile.write(b'*%d\r\n' % len(keys) + b''.join(bulk(k) for k in keys))
                    elif cmd == b'TYPE':
                        v = store.get(args[1])
                        self.wfile.write(b'+none\r\n' if v is None else b'+hash\r\n' if isinstance(v, dict) else b'+string\r\n')
                    elif cmd == b'HSET':
                        h = store.setdefault(args[1], {})
                        for i in range(2, len(args) - 1, 2):
                            h[args[i]] = args[i + 1]
                        self.wfile.write(b':%d\r\n' % ((len(args) - 2) // 2))
                    elif cmd == b'HGET':
                        value = store.get(args[1], {}).get(args[2])
                        self.wfile.write(b'$-1\r\n' if value is None else bulk(value))
                    elif cmd == b'HGETALL':
                        h = store.get(args[1], {})
                        flat = [x for kv in h.items() for x in kv]
                        self.wfile.write(b'*%d\r\n' % len(flat) + b''.join(bulk(x) for x in flat))
                    else:
                        self.wfile.write(b'-ERR unknown command\r\n')

        self.server = socketserver.ThreadingTCPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
