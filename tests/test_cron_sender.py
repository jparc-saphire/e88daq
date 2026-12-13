import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'nestdaq/lib'))
import cron_sender as c


class CronSenderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        settings = patch.multiple(c, HERE=root, STATE=root/'local', DISABLED=root/'.disabled')
        settings.start()
        self.addCleanup(settings.stop)
        c.secure_state()
        self.table = root / 'table'
        self.table.write_bytes(b'MAILTO=""\n# original\n0 1 * * * /bin/true\n')
        fake = root / 'crontab'
        fake.write_text('#!/bin/sh\ncase "$1" in\n-l) cat "$TABLE";;\n-) cat >"$TABLE";;\n*) exit 2;;\nesac\n')
        fake.chmod(0o700)
        env = patch.dict(os.environ, PATH=str(root)+':/usr/bin:/bin', TABLE=str(self.table))
        env.start()
        self.addCleanup(env.stop)

    def test_preserve_cron_and_disable(self):
        old = c.current()
        c.edit(True)
        c.edit(True)
        self.assertTrue(c.current().startswith(old))
        self.assertEqual(c.current().count(c.MARKER.encode()), 1)
        c.edit(False)
        self.assertTrue(c.DISABLED.exists())
        self.assertEqual(c.current(), old)
        self.assertEqual(c.tick({}), 0)

    def test_competing_entry_and_lock(self):
        self.table.write_bytes(b'* * * * * other # e16-status-sender\n')
        with self.assertRaises(RuntimeError):
            c.edit(True)
        with c.lock('stream.lock') as held:
            self.assertTrue(held)
            self.assertEqual(c.tick({}), 0)
        with c.lock('stream.lock') as released:
            self.assertTrue(released)

    def test_disconnect_and_restart(self):
        with patch.object(c.time, 'sleep', lambda n, pause=c.time.sleep: pause(0.05)):
            for attempt in range(2):
                with c.lock('stream.lock') as acquired, (c.STATE/'test.log').open('a') as log:
                    self.assertTrue(acquired)
                    rc = c.supervise(['/bin/sleep', '10'], ['/bin/false'], os.environ, log)
                    self.assertEqual(rc, 1)

    def test_wrong_host(self):
        (c.HERE/'sender.json').write_text('{"host":"invalid.test","uid":0}')
        with patch.object(sys, 'argv', ['cron_sender.py', 'install']), self.assertRaises(SystemExit):
            c.main()
        self.assertNotIn(c.MARKER.encode(), c.current())
