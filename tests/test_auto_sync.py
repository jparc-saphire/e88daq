import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_session_server import m


class SyncTests(unittest.TestCase):
    def test_status_and_client_exclusion(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'status'
            sync = m.AutoSync(path)
            token = 'a' * 32
            self.assertIn('error', sync.poll(token))
            for raw in ('{', '{}', '{"state":"UNKNOWN","run":2}', '{"state":"RUNNING","run":true}'):
                path.write_text(raw)
                self.assertIn('error', sync.poll(token))
            path.write_text('{"state":"STOPPED","run":2}')
            self.assertTrue(sync.poll(token)['fresh'])
            self.assertFalse(sync.poll(token)['fresh'])
            self.assertIn('error', sync.poll('b' * 32))
            generation = sync.poll(token)['generation']
            sync.until = 0
            renewed = sync.poll(token)
            self.assertTrue(renewed['fresh'])
            self.assertEqual(renewed['generation'], generation)
            sync.until = 0
            other = sync.poll('b' * 32)['generation']
            self.assertNotEqual(other, generation)
            sync.until = 0
            self.assertNotIn(sync.poll(token)['generation'], (generation, other))
            os.utime(path, (1, 1))
            self.assertIn('error', sync.poll(token))

    def test_shared_mode_and_racing_pages(self):
        from unittest.mock import Mock
        reader = Mock()
        sync = m.SyncMode(reader)
        first, second = 'a' * 32, 'b' * 32
        initial = sync.status()
        self.assertFalse(initial['enabled'])
        owned = sync.change(True, initial['version'], first)['mode']
        self.assertTrue(owned['enabled'])
        self.assertNotIn(first, str(owned))
        lost = sync.change(True, initial['version'], second)
        self.assertFalse(lost['changed'])
        self.assertEqual(lost['mode'], owned)
        version = owned['version']
        self.assertTrue(sync.poll(second, version, '')['disarmed'])
        reader.poll.assert_not_called()
        reader.poll.return_value = {'error': 'Missing, stale or invalid E16 status'}
        self.assertIn('error', sync.poll(first, version, 'Waiting'))
        self.assertTrue(sync.status()['enabled'])
        self.assertEqual(sync.status()['note'], 'Waiting')
        sync.seen -= 6
        self.assertTrue(sync.status()['waiting'])

        def cancel_during_lookup(token):
            self.assertTrue(sync.change(False, version, '')['changed'])
            return {'state': 'RUNNING'}

        reader.poll.side_effect = cancel_during_lookup
        result = sync.poll(first, version, '')
        self.assertTrue(result['disarmed'])
        self.assertNotIn('state', result)
        off = sync.status()
        self.assertFalse(off['enabled'])
        self.assertTrue(sync.change(True, off['version'], second)['changed'])
        self.assertFalse(sync.change(False, version, '')['changed'])
        self.assertTrue(sync.status()['enabled'])
        self.assertTrue(sync.poll(first, version, '')['disarmed'])
        sync.reset()
        self.assertFalse(sync.status()['enabled'])

    def test_shared_recording_status(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'timeframe'
            path.mkdir()
            (path / 'force-end.id').write_text('c' * 32)
            sessions = m.Sessions({'SESSION_OUT_BASE': root, 'SESSION_DATA_DIR': root}, None)
            sessions.state = lambda: dict(out=root, running=True, no_file=True)
            from unittest.mock import Mock
            sessions.start_driver = Mock()
            initial = sessions.recording()
            with self.assertRaises(ValueError):
                sessions.change_sync('wrong', True, initial['sync']['version'], 'a' * 32)
            sessions.change_sync(initial['end_id'], True, initial['sync']['version'], 'a' * 32)
            observer = sessions.recording()
            self.assertTrue(observer['sync']['enabled'])
            self.assertNotIn('a' * 32, str(observer))
            sessions.change_sync(observer['end_id'], False, observer['sync']['version'], '')
            self.assertFalse(sessions.recording()['sync']['enabled'])
            sessions.force_end(initial['end_id'])
            with self.assertRaises(ValueError):
                sessions.change_sync(initial['end_id'], True, sessions.sync.status()['version'], 'a' * 32)

    def test_redis_sources(self):
        from fake_redis import FakeRedis
        server = FakeRedis()
        self.addCleanup(server.close)
        env = {'E16_SOURCE': 'redis', 'E16_HEARTBEAT_HASH': 'beat'}
        for source, db in [('METRICS', 1), ('RUN', 2)]:
            env.update({'E16_' + source + '_' + key: str(value) for key, value in
                        [('HOST', '127.0.0.1'), ('PORT', server.port), ('DB', db)]})
        sync = m.AutoSync(None, env)
        token = 'a' * 32
        field = b'TrgBuilder-0'
        metrics = server.dbs[1]
        metrics[b'metrics:state-id'] = {field: b'11'}
        server.dbs[2][b'run_info:latest_run_number'] = b'41'
        self.assertIn('error', sync.poll(token))
        metrics[b'beat'] = {field: str(m.time.time()).encode()}
        self.assertEqual(sync.poll(token)['state'], 'STOPPED')
        metrics[b'metrics:state-id'][field] = b'12'
        metrics[b'metrics:start_time'] = {field: b'new'}
        server.dbs[2][b'run_info:latest_run_number'] = b'42'
        self.assertEqual(sync.poll(token), dict(state='RUNNING', run=42, start='new', fresh=False,
                                                generation=sync.generation))
        del env['E16_HEARTBEAT_HASH']
        key = b'metrics:last-update-ns'
        for invalid in (b'bad', b'1', str(m.time.time_ns() + 10**10).encode(), str(int(m.time.time())).encode()):
            metrics[key] = {field: invalid}
            self.assertIn('error', sync.poll(token))
        metrics[key] = {field: str(m.time.time_ns()).encode()}
        self.assertEqual(sync.poll(token)['run'], 42)
        import e16_status
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'status.json'
            e16_status.publish(path, env)
            reader = m.AutoSync(path, {'E16_SOURCE': 'export'})
            self.assertEqual(reader.poll(token)['run'], 42)
            metrics[b'metrics:state-id'][field] = b'11'
            e16_status.publish(path, env)
            self.assertEqual(reader.poll(token)['state'], 'STOPPED')
        env['E16_HEARTBEAT_HASH'] = 'beat'
        for state in (b'2', b'3', b'13', b'99'):
            metrics[b'metrics:state-id'][field] = state
            self.assertIn('error', sync.poll(token))
        metrics[b'metrics:state-id'][field] = b'11'
        metrics[b'beat'][field] = b'1'
        self.assertIn('error', sync.poll(token))

    def test_export_to_controller(self):
        import e16_status
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'status.json'
            token = 'b' * 32
            sync = m.AutoSync(path, {'E16_SOURCE': 'export'})
            item = dict(state='RUNNING', run=7, updated_ns=m.time.time_ns(), start='now')
            with patch.object(e16_status, 'e16_snapshot', return_value=item):
                e16_status.publish(path, {})
                self.assertEqual(sync.poll(token)['start'], 'now')
                self.assertEqual(path.stat().st_mode & 0o777, 0o644)
                old = path.read_bytes()
                with patch.object(e16_status.os, 'replace', side_effect=OSError):
                    with self.assertRaises(OSError):
                        e16_status.publish(path, {})
                self.assertEqual(path.read_bytes(), old)
                self.assertEqual(list(Path(root).iterdir()), [path])
                item['updated_ns'] = 1
                e16_status.publish(path, {})
                self.assertIn('error', sync.poll(token))
            path.unlink()
            os.mkfifo(path)
            self.assertIn('error', sync.poll(token))
            path.unlink()
            path.symlink_to('/dev/null')
            self.assertIn('error', sync.poll(token))

    def test_no_local_fallback(self):
        import e16_status
        import sys
        with tempfile.TemporaryDirectory() as root:
            result = subprocess.run([sys.executable, e16_status.__file__, '--once', root],
                                    capture_output=True, text=True)
            self.assertIn('not on NFS', result.stderr)
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_ssh_receiver(self):
        import e16_status
        import io
        import json
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            path = directory / 'status.json'
            sample = dict(updated_ns=m.time.time_ns(), state='RUNNING', run=42, start='new')
            def frame(**changes):
                return (json.dumps({**sample, **changes}) + '\n').encode()
            e16_status.receive(directory, io.BytesIO(frame() + frame(state='STOPPED')))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            sync = m.AutoSync(path, {'E16_SOURCE': 'export'})
            self.assertEqual(sync.poll('c' * 32)['state'], 'STOPPED')
            old = path.read_bytes()
            for bad in (frame(updated_ns=1), frame(run=True), frame(start=None), frame(state='ERROR'),
                        frame(extra='x'), frame()[:-1], b'x' * 4097 + b'\n', b'[]\n'):
                with self.assertRaises(ValueError):
                    e16_status.receive(directory, io.BytesIO(bad))
                self.assertEqual(path.read_bytes(), old)
            with self.assertRaises(ValueError):
                e16_status.receive(directory, io.BytesIO(frame() + frame(updated_ns=sample['updated_ns']-1)))

    def test_ssh_cli(self):
        import e16_status
        import sys
        from fake_redis import FakeRedis
        server = FakeRedis()
        self.addCleanup(server.close)
        field = b'TrgBuilder-0'
        server.dbs[1].update({b'metrics:state-id': {field: b'12'}, b'metrics:start_time': {field: b'new'},
                              b'metrics:last-update-ns': {field: str(m.time.time_ns()).encode()}})
        server.data[b'run_info:latest_run_number'] = b'42'
        env = {}
        for source, db in [('METRICS', 1), ('RUN', 0)]:
            for key, value in [('HOST', '127.0.0.1'), ('PORT', server.port), ('DB', db)]:
                env['E16_' + source + '_' + key] = str(value)
        cli = [sys.executable, e16_status.__file__]
        raw = subprocess.check_output(cli + ['--stream', '--once'], env=env)
        with tempfile.TemporaryDirectory() as root:
            receiver = cli + ['--receive', root]
            refused = subprocess.run(receiver, input=raw, env={'SSH_ORIGINAL_COMMAND': 'other'}, capture_output=True)
            self.assertNotEqual(refused.returncode, 0)
            self.assertFalse((Path(root) / 'status.json').exists())
            subprocess.run(receiver, input=raw, env={'SSH_ORIGINAL_COMMAND': 'e16-status'}, check=True)
            sync = m.AutoSync(Path(root) / 'status.json', {'E16_SOURCE': 'export'})
            self.assertEqual(sync.poll('a' * 32)['run'], 42)

    def test_sender_reports_rejection_without_emitting_a_frame(self):
        import e16_status
        import io
        import sys
        from contextlib import redirect_stdout, redirect_stderr
        from unittest.mock import patch
        env = {f'E16_{group}_{name}': value for group in ('METRICS', 'RUN')
               for name, value in [('HOST', 'localhost'), ('PORT', '1'), ('DB', '0')]}
        now = m.time.time_ns()
        good = [b'12', b'new', str(now).encode()]
        for reason, run, after in [
                ('latest_run_number missing', None, good),
                ('latest_run_number invalid', b'not-a-run', good),
                ('heartbeat missing', b'42', [b'12', b'new', None]),
                ('heartbeat has invalid format', b'42', [b'12', b'new', b'bad']),
                ('heartbeat stale: age_ns=', b'42', [b'12', b'new', b'1']),
                ('heartbeat future: age_ns=', b'42', [b'12', b'new', str(now+10**10).encode()]),
                ('start_time missing', b'42', [b'12', None, good[2]]),
                ('state-id 2', b'42', [b'2', None, good[2]]),
                ('changed during sampling', b'42', [b'11', None, good[2]])]:
            before = good if reason == 'changed during sampling' else after
            out, err = io.StringIO(), io.StringIO()
            with patch.dict(os.environ, env, clear=True), patch.object(sys, 'argv', ['sender', '--once', '--stream']), \
                    patch.object(e16_status.redis_lite, 'commands', side_effect=[before, [run], after]), \
                    redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(e16_status.main(), 1)
            self.assertEqual(out.getvalue(), '')
            self.assertIn(reason, err.getvalue())

    def test_ready_observation_clock(self):
        from unittest.mock import patch
        import e16_status
        env = {f'E16_{group}_{name}': value for group in ('METRICS', 'RUN')
               for name, value in [('HOST', 'localhost'), ('PORT', '1'), ('DB', '0')]}
        now = 1797134429103828046
        old = b'1797107579601016977'

        def sample(state=b'11', beat=old, elapsed=0, changed=False):
            before = [state, b'old', beat]
            after = [state, b'new', beat] if changed else before
            with patch.object(e16_status.time, 'time_ns', side_effect=[now, now+elapsed]), \
                    patch.object(e16_status.redis_lite, 'commands', side_effect=[before, [b'42'], after]):
                return e16_status.e16_snapshot(env)

        with self.assertRaisesRegex(ValueError, 'stale'):
            sample()
        env['E16_READY_CLOCK'] = 'observation'
        self.assertEqual(sample(), dict(state='STOPPED', start='old', run=42, updated_ns=now))
        for invalid in (None, b'bad', b'1', b'1797107579', str(now+1).encode()):
            with self.assertRaises(ValueError):
                sample(beat=invalid)
        for state in (b'12', b'3', b'2'):
            with self.assertRaises(ValueError):
                sample(state)
        with self.assertRaisesRegex(ValueError, 'changed'):
            sample(changed=True)
        with self.assertRaisesRegex(ValueError, 'stale'):
            sample(elapsed=3_000_000_001)
        self.assertEqual(sample(b'12', str(now-100).encode())['updated_ns'], now-100)

    def test_receiver_skips_expired_and_future_without_refreshing(self):
        import e16_status
        import io
        import json
        from contextlib import redirect_stderr
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            path = directory / 'status.json'
            now = m.time.time_ns()
            def frame(stamp, state):
                return (json.dumps(dict(updated_ns=stamp, state=state, run=42, start='new'))+'\n').encode()
            events = [frame(now-3_000_000_000, 'RUNNING'), frame(now-3_000_000_001, 'STOPPED'),
                      frame(now+1, 'STOPPED'), frame(now, 'RUNNING'), b'']
            history = []
            class Stream:
                def readline(self, size):
                    if path.exists():
                        history.append((path.stat().st_ino, json.loads(path.read_bytes())))
                    return events.pop(0)
            err = io.StringIO()
            with patch.object(e16_status.time, 'time_ns', return_value=now), \
                    patch.object(e16_status.os, 'fsync') as sync, redirect_stderr(err):
                e16_status.receive(directory, Stream())
                sync.assert_not_called()
            self.assertEqual(history[:3], [history[0]]*3)
            self.assertEqual(history[-1][1]['updated_ns'], now)
            self.assertTrue(all(x[1]['state'] == 'RUNNING' for x in history))
            self.assertIn('age_ns=3000000001', err.getvalue())
            self.assertIn('resumed after 2', err.getvalue())

    def test_stream_waits_for_fresh_running_metrics(self):
        import e16_status
        import io
        import json
        import sys
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        env = {f'E16_{group}_{name}': value for group in ('METRICS', 'RUN')
               for name, value in [('HOST', 'localhost'), ('PORT', '1'), ('DB', '0')]}
        env['E16_READY_CLOCK'] = 'observation'
        now = 1797172431628095390
        old = b'1797172412872818288'
        ready = [b'11', b'old', old]
        stale = [b'12', b'new', old]
        behind = [b'12', b'new', str(now-1).encode()]
        fresh = [b'12', b'new', str(now+1_000_000_000).encode()]
        replies = [ready, [b'42'], ready, ready, [b'43'], stale,
                   stale, [b'43'], stale, behind, [b'43'], behind,
                   fresh, [b'43'], fresh, BrokenPipeError()]
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch.object(sys, 'argv', ['sender', '--stream']), \
                patch.object(e16_status.redis_lite, 'commands', side_effect=replies), \
                patch.object(e16_status.time, 'time_ns', side_effect=[now, now, now, now, now, now, now,
                                                                    now+10**9, now+10**9, now+10**9]), \
                patch.object(e16_status.time, 'sleep') as sleep, redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(e16_status.main(), 1)
        self.assertEqual(sleep.call_count, 5)
        samples = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([(s['state'], s['run']) for s in samples], [('STOPPED', 42), ('RUNNING', 43)])
        self.assertEqual(samples[-1]['updated_ns'], int(fresh[2]))
        self.assertIn('Publishing resumed after 3 skipped', err.getvalue())

    def test_stream_survives_unavailable_trigger_builder_states(self):
        import e16_status
        import io
        import json
        import sys
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        env = {f'E16_{group}_{name}': value for group in ('METRICS', 'RUN')
               for name, value in [('HOST', 'localhost'), ('PORT', '1'), ('DB', '0')]}
        now = 1700000000000000000
        stamp = str(now).encode()
        replies = []

        def sample(state, run, start=None, heartbeat=None):
            metrics = [state, start, heartbeat]
            replies.extend([metrics, [run], metrics])

        sample(b'11', b'41', heartbeat=stamp)
        sample(b'15', b'41')
        sample(None, None)
        sample(b'invalid', b'42')
        sample(b'3', b'42')
        sample(b'12', b'43', b'new', str(now-5_000_000_000).encode())
        sample(b'12', b'43', b'new', stamp)
        replies.append(BrokenPipeError())
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch.object(sys, 'argv', ['sender', '--stream']), \
                patch.object(e16_status.redis_lite, 'commands', side_effect=replies), \
                patch.object(e16_status.time, 'time_ns', return_value=now), \
                patch.object(e16_status.time, 'monotonic', return_value=1.0), \
                patch.object(e16_status.time, 'sleep') as sleep, redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(e16_status.main(), 1)
        self.assertEqual([call.args for call in sleep.call_args_list], [(1.0,)] * 7)
        samples = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([(s['state'], s['run']) for s in samples], [('STOPPED', 41), ('RUNNING', 43)])
        self.assertIn('state-id 15', err.getvalue())
        self.assertIn('Publishing resumed after 5 skipped', err.getvalue())

    def test_running_timeseries_clock(self):
        import e16_status
        from unittest.mock import patch
        env = {f'E16_{group}_{name}': value for group in ('METRICS', 'RUN')
               for name, value in [('HOST', 'localhost'), ('PORT', '1'), ('DB', '0')]}
        env.update(E16_RUNNING_CLOCK='timeseries', E16_READY_CLOCK='observation')
        now = 1800000000000000000
        ms = now // 1000000
        def start(seconds):
            return e16_status.time.strftime('%Y-%m-%dT%H:%M:%S',
                e16_status.time.localtime(now//10**9-seconds)).encode()
        run = [b'12', start(60), str(now-5648000000).encode()]
        ready = [b'11', start(60), run[2]]
        def sample(ts, before=run, after=run):
            replies = [before, [b'42']]
            if before[0] == b'12':
                replies.append([ts] if not isinstance(ts, Exception) else ts)
            replies.append(after)
            with patch.object(e16_status.redis_lite, 'commands', side_effect=replies) as commands, \
                    patch.object(e16_status.time, 'time_ns', return_value=now):
                result = e16_status.e16_snapshot(env)
                if before[0] == b'12':
                    self.assertEqual(commands.call_args_list[2].args[1], [('TS.GET', 'ts:TrgBuilder-0:state-id')])
                return result
        # Exercise RESP wire types rather than assuming only bulk replies.
        import io
        for ts in (b':1799999999381', b'+1799999999381', b'$13\r\n1799999999381'):
            for value in (b'+12', b'$2\r\n12', b':12'):
                with self.subTest(timestamp=ts, value=value):
                    wire = b'*2\r\n' + ts + b'\r\n' + value + b'\r\n'
                    point = e16_status.redis_lite.decode(io.BytesIO(wire))
                    self.assertEqual(sample(point)['updated_ns'], now-619000000)
        fresh = [ms-619, b'12']
        self.assertEqual(sample(fresh), dict(state='RUNNING', run=42,
                         updated_ns=now-619000000, start=run[1].decode()))
        self.assertEqual(sample([ms-3000, b'12'])['updated_ns'], now-3000000000)
        self.assertEqual(sample(None, ready, ready)['updated_ns'], now)
        for ts in (None, [], [ms], [ms,b'11'], [ms,b'bad'], [ms, '11'], [ms, 11],
                   [ms, '12.0'], [ms, b'12 '], [ms, 12.0], [ms, True], [ms, None],
                   [str(ms)+' ', '12'], [b'+123', b'12'], [float(ms), b'12'], [None, '12'],
                   [ms-3001,b'12'], [ms+1,b'12'], e16_status.redis_lite.RedisError('missing key')):
            with self.subTest(ts=ts), self.assertRaises(e16_status.PendingSnapshot):
                sample(ts)
        with self.assertRaises(e16_status.PendingSnapshot):
            sample(fresh, after=ready)
        recent = [b'12', start(1), run[2]]
        with self.assertRaises(e16_status.PendingSnapshot):
            sample([ms-1500,b'12'], recent, recent)
        with self.assertRaises(e16_status.PendingSnapshot):
            sample([ms-3001,b'12'], run[:2]+[str(now).encode()], run[:2]+[str(now).encode()])
