"""Session-scoped E16 tracking. The UI is never the owner of a transition."""
import http.client
import json
import threading
import time
from pathlib import Path

import redis_lite
from webctl_client import Webctl


FROM = {'CONNECT': 'IDLE', 'INIT TASK': 'DEVICE READY', 'RUN': 'READY',
        'STOP': 'RUNNING', 'RESET TASK': 'READY', 'RESET DEVICE': 'DEVICE READY', 'END': 'IDLE'}
TARGET = {'CONNECT': 'DEVICE READY', 'INIT TASK': 'READY', 'RUN': 'RUNNING',
          'STOP': 'READY', 'RESET TASK': 'DEVICE READY', 'RESET DEVICE': 'IDLE', 'END': 'EXITING'}
SHUTDOWN = ('STOP', 'RESET TASK', 'RESET DEVICE', 'END')


def summary(message, expected):
    """Require the exact launcher inventory, including each process instance ID."""
    actual = {}
    for service in message.get('services') or []:
        for device in service.get('instances') or []:
            name = service['service']
            if name in actual or device['instance'] != expected.get(name):
                return None
            actual[name] = device['state'].upper()
    if not actual or actual.keys() != expected.keys():
        return None
    states = set(actual.values())
    return states.pop() if len(states) == 1 else None


class Tracker:
    """Track the E16 run that E88 joined, even while STOP is outstanding."""
    def __init__(self):
        self.joined = None
        self.stop = False
        self.manual = False
        self.check = None
        self.high = -1

    def observe(self, sample, state, number, now):
        if 'error' in sample or sample.get('run', -1) < self.high:
            self.check = None
            return None
        run = self.high = sample['run']
        running = sample['state'] == 'RUNNING'
        identity = (run, sample.get('start'))
        rollover = self.joined and run > self.joined[0] and (
            identity[1] is None or identity[1] != self.joined[1])
        if self.joined and (not running or rollover):
            self.stop = True
        if state not in ('READY', 'RUNNING') or not number:
            self.check = None
            return None
        key = (state, number, identity, running, sample['generation'])
        previous, self.check = self.check, (key, now)
        if not previous or previous[0] != key or sample['fresh'] or now - previous[1] >= 5:
            return None
        if self.manual and not self.joined:
            # A manual STOP before the first valid sample still needs a boundary.
            self.joined = identity
            return None
        if state == 'RUNNING':
            if not self.joined and running:
                self.joined = identity
            if self.stop:
                return 'STOP'
        elif running:
            if self.joined and (identity[1] is not None or self.manual) and not rollover:
                return None
            self.joined = identity
            self.stop = self.manual = False
            return 'RUN'
        return None


class Driver:
    """All decisions and sends are serialized with OFF and force-end by Sessions.lock."""
    def __init__(self, sessions, out, token, version, resume, devices):
        self.sessions = sessions
        self.out = out
        self.folder = Path(out) / 'timeframe'
        self.token, self.version = token, version
        self.initializing = resume
        self.original = devices
        self.deadline = time.monotonic() + 180
        self.tracker = Tracker()
        self.link = self.state = self.pending = None
        self.updated = self.consumed = 0
        self.index = 0
        self.end_id = None
        self.done = False
        self.number = self.latest = None

    def current(self):
        return not self.done and self.sessions.sync.version == self.version

    def note(self, text):
        mode = self.sessions.sync
        with mode.lock:
            if self.current():
                mode.note = text
                mode.seen = time.monotonic()

    def run(self):
        try:
            self.loop()
        except Exception as exc:
            with self.sessions.lock:
                if self.current():
                    self.sessions.fail_recovery(f'Server sync failed ({type(exc).__name__}): {exc}')

    def loop(self):
        s = self.sessions
        while self.current():
            with s.lock:
                if not self.current():
                    return
                if self.initializing and time.monotonic() > self.deadline:
                    raise ValueError('Controller initialization timed out')
                state = s.state()
                if state.get('out') != self.out or not state.get('running'):
                    return
                self.end_id = s.end_id(state)
                if self.end_id and state['controller_up']:
                    break
                self.note('Waiting for controller')
            time.sleep(0.5)
        if not self.current():
            return
        self.expected = json.loads((self.folder / 'controller-devices.json').read_text())
        self.devices = json.dumps(sorted((k, 1) for k in self.expected), separators=(',', ':'))
        if self.initializing and self.devices != self.original:
            raise ValueError('Service list changed during recovery')
        port = redis_lite.chain_port(self.folder)
        threading.Thread(target=self.listen, daemon=True).start()
        while self.current():
            start = time.monotonic()
            sample = s.sync.poll(self.token, self.version, s.sync.note)
            if sample.get('disarmed'):
                return
            try:
                numbers = redis_lite.commands(port, [('GET', 'run_info:run_number'),
                                                     ('GET', 'run_info:latest_run_number')], timeout=1)
                number, latest = (int(v) if v else None for v in numbers)
            except (OSError, redis_lite.RedisError, ValueError):
                number = latest = None
            with s.lock:
                if not self.current():
                    return
                self.number, self.latest = number, latest
                now = time.monotonic()
                if now - start >= 2:
                    sample = {'error': 'Slow status read'}
                self.tick(sample, now)
            time.sleep(max(0, 1 - (time.monotonic() - start)))

    def listen(self):
        s = self.sessions
        while self.current():
            try:
                with Webctl(s.env['SESSION_WEBCTL']) as ws:
                    while self.current():
                        raw = ws.receive()
                        if not raw.startswith('{'):
                            continue
                        message = json.loads(raw)
                        if message.get('type') != 'state-summary-table':
                            continue
                        state = summary(message, self.expected)
                        stamp = time.monotonic()
                        with s.lock:
                            if not self.current():
                                return
                            self.link, self.state, self.updated = ws, state, stamp
            except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
                pass
            finally:
                with s.lock:
                    self.link = self.state = None
                    self.tracker.check = None
            time.sleep(1)

    def dispatch(self, command, manual=False):
        s = self.sessions
        now = time.monotonic()
        if (not self.current() or self.pending or not self.link or now - self.updated > 3 or
                command not in FROM or self.state != FROM[command]):
            raise ValueError('Waiting for all devices or command acknowledgement')
        info = s.state()
        if (info.get('out') != self.out or not info.get('controller_up') or
                s.end_id(info) != self.end_id or (self.folder / f'force-end-{self.end_id}.request').exists()):
            raise ValueError('Session changed or ending')
        if manual and (s.recovery or self.initializing):
            raise ValueError('Turn off Auto sync before ending or overriding recovery')
        if command == 'RUN' and (not self.number or self.number <= (self.latest or 0)):
            raise ValueError('Check next run number')
        self.pending = (command, now)
        self.tracker.check = None
        if manual and command == 'STOP':
            self.tracker.manual = True
        if manual and command == 'RUN':
            self.tracker = Tracker()
        if command in ('CONNECT', 'INIT TASK'):
            self.link.send('redis-set', 'true', name='wait-device-ready')
            self.link.send('redis-set', 'true', name='wait-ready')
        if command == 'STOP':
            self.link.send('redis-incr', 'run_number')
        self.link.send('redis-publish', command, services=['all'], instances=['all'])
        with (s.base / 'sessions.jsonl').open('a') as log:
            log.write(json.dumps(dict(time=time.time(), out=self.out, action='sync-transition',
                                      transition=command, manual=manual, run=self.latest if command == 'STOP'
                                      else self.number)) + '\n')
        self.note('Sent ' + command)
        if command == 'END':
            self.done = True
            if manual:
                s.sync.reset()

    def tick(self, sample, now):
        s = self.sessions
        if self.initializing and now > self.deadline:
            raise ValueError('Controller initialization timed out')
        fresh = self.link and self.updated > self.consumed and now - self.updated <= 3
        state = self.state if fresh else None
        if fresh:
            self.consumed = self.updated
        if self.pending:
            command, sent = self.pending
            if state != TARGET[command] or self.updated <= sent:
                if now - sent > 180:
                    raise ValueError('No acknowledgement for ' + command)
                if command == 'RUN' and sample.get('state') == 'STOPPED':
                    self.tracker.stop = True
                if s.recovery and not s.recovery.handoff:
                    s.advance_recovery(self.token, self.version, '', False, sample, self.devices, str(self.index))
                self.note('Waiting for ' + command)
                return
            self.pending = None
        if not fresh:
            if now - self.updated > 3:
                self.tracker.check = None
                self.note('Waiting for controller summary')
            return
        if self.initializing:
            if state == 'READY':
                self.initializing = False
            elif state in ('IDLE', 'DEVICE READY'):
                self.dispatch('CONNECT' if state == 'IDLE' else 'INIT TASK')
                return
            else:
                self.note('Waiting for original devices')
                return
        if s.sync.reconfig:
            run = str(self.latest) if state == 'RUNNING' and self.latest and self.tracker.joined else ''
            reply = s.advance_recovery(self.token, self.version, run, self.index == 3 and state == 'IDLE',
                                       sample, self.devices, str(self.index))
            if reply.get('disarmed'):
                return
            if reply.get('recovery'):
                cmd = SHUTDOWN[self.index]
                if state == FROM[cmd] and (cmd != 'END' or reply['end_authorized']):
                    self.dispatch(cmd)
                    self.index += 1
                return
        number = self.latest if state == 'RUNNING' else self.number
        command = self.tracker.observe(sample, state, number, now)
        if command:
            self.dispatch(command)
        elif 'error' in sample:
            self.note(sample['error'])
        else:
            self.note(f"E16 run {sample['run']} {sample['state']} / E88 {state or 'transitioning'}")
