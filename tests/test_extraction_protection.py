"""Real local archive operations, with deterministic stop/reset and publication races."""
import io
import lzma
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

import app
import extraction_guard as guard


class ExtractionProtectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.dest = self.root / 'out'
        self.dest.mkdir()
        self.limiter = app.AdjustableConcurrencyLimiter(1)
        self.enter_patch(patch.multiple(
            app, ALLOWED_ROOT=self.root, DEFAULT_MOUNT_PATH=str(self.root),
            extraction_status={}, active_batches=set(), extraction_concurrency_limiter=self.limiter,
            extraction_control={'stop': False, 'pause': False, 'paused_tasks': {}},
        ))
        self.client = app.app.test_client()

    def enter_patch(self, mock):
        mock.start()
        self.addCleanup(mock.stop)

    def archive(self, name, entries):
        path = self.root / name
        with zipfile.ZipFile(path, 'w') as archive:
            for key, content in entries.items():
                archive.writestr(key, content)
        return path

    def submit(self, *paths, delete=True, mode='to_specified'):
        response = self.client.post('/api/extract', json={
            'archives': [str(p) for p in paths], 'extract_to': str(self.dest),
            'auto_delete_success': delete, 'extract_mode': mode,
        })
        self.assertEqual(response.status_code, 200, response.json)
        return response.json['tasks']

    def wait(self, tasks):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            with app.control_lock:
                if not app.active_batches:
                    break
            time.sleep(0.01)
        else:
            self.fail('workers did not finish')
        self.assertFalse(list(self.root.rglob('.fnos-stage-*')))
        results = self.client.get('/api/status').json
        return {Path(name).name: results[key] for key, name in tasks.items()}

    def test_serial_and_concurrent_collisions_preserve_both_archives(self):
        for limit in (1, 2):
            with self.subTest(limit=limit):
                self.limiter.set_limit(limit)
                a = self.archive('a.zip', {'folder/file.txt': 'first', 'extra.txt': 'one'})
                b = self.archive('b.zip', {'folder/file.txt': 'second'})
                originals = [p.read_bytes() for p in (a, b)]
                states = self.wait(self.submit(a, b))
                self.assertEqual([p.read_bytes() for p in (a, b)], originals)
                self.assertEqual(list(self.dest.iterdir()), [])
                for state in states.values():
                    self.assertEqual(state['status'], 'failed', state)
                    self.assertIn('重名', state['message'])

    def test_shared_directory_accepts_distinct_files_and_deletes_verified_sources(self):
        a = self.archive('a.zip', {'folder/one': 'one', 'empty/': ''})
        b = self.archive('b.zip', {'folder/two': 'two'})
        self.limiter.set_limit(2)
        for state in self.wait(self.submit(a, b)).values():
            self.assertEqual(state.get('auto_delete'), {'status': 'deleted'}, state)
        self.assertFalse(a.exists() or b.exists())
        self.assertEqual((self.dest / 'folder/one').read_text(), 'one')
        self.assertEqual((self.dest / 'folder/two').read_text(), 'two')
        self.assertTrue((self.dest / 'empty').is_dir())

    def test_existing_output_with_and_without_auto_delete(self):
        path = self.dest / 'before'
        path.write_text('old')
        archive = self.archive('a.zip', {'before': 'new', 'extra': 'also new'})
        for delete in (True, False):
            state = self.wait(self.submit(archive, delete=delete))['a.zip']
            self.assertEqual(state['status'], 'failed')
            self.assertEqual(path.read_text(), 'old')
            self.assertFalse((self.dest / 'extra').exists())
            self.assertTrue(archive.exists())

    @unittest.skipUnless(hasattr(os, 'O_PATH') or hasattr(os, 'O_SEARCH'), 'needs search-only handles')
    def test_share_with_traverse_only_parent(self):
        parent = self.root / 'appshare'
        self.dest = parent / 'archives'
        self.dest.mkdir(parents=True)
        path = self.archive('share.zip', {'folder/result.txt': 'preserved'})
        parent.chmod(0o111)
        try:
            state = self.wait(self.submit(path, delete=False))['share.zip']
            self.assertEqual(state['status'], 'success', state)
            self.assertEqual((self.dest / 'folder/result.txt').read_text(), 'preserved')
            self.assertTrue(path.exists())
            self.assertFalse(list(self.dest.glob('.fnos-stage-*')))
        finally:
            parent.chmod(0o700)

    def test_same_name_mode_and_repeat(self):
        a = self.archive('a.zip', {'shared': 'a'})
        b = self.archive('b.zip', {'shared': 'b'})
        first = self.wait(self.submit(a, b, mode='to_same_name', delete=False))
        second = self.wait(self.submit(a, b, mode='to_same_name'))
        for path in (a, b):
            self.assertEqual(first[path.name]['status'], 'success', first)
            self.assertEqual(second[path.name]['status'], 'failed', second)
            self.assertTrue(path.exists())
            self.assertEqual((self.root / path.stem / 'shared').read_text(), path.stem)

    def test_one_failed_archive_prevents_deleting_successful_siblings(self):
        a = self.archive('a.zip', {'output': 'data'})
        broken = self.root / 'broken.zip'
        broken.write_bytes(b'not a zip')
        states = self.wait(self.submit(a, broken))
        self.assertEqual(states[a.name]['auto_delete']['status'], 'skipped')
        self.assertTrue(a.exists() and broken.exists())
        self.assertEqual((self.dest / 'output').read_text(), 'data')

    def test_stop_then_reset_and_new_batch_cannot_revive_old_work(self):
        a = self.archive('old.zip', {'old': 'a'})
        b = self.archive('new.zip', {'new': 'b'})
        self.limiter.acquire()
        try:
            tasks = self.submit(a)
            self.assertEqual(self.client.post('/api/extraction/stop').status_code, 200)
            self.assertEqual(self.client.post('/api/extraction/reset').status_code, 409)
            tasks.update(self.submit(b))
        finally:
            self.limiter.release()
        states = self.wait(tasks)
        self.assertEqual(states[a.name]['status'], 'stopped')
        self.assertTrue(a.exists())
        self.assertFalse((self.dest / 'old').exists())
        self.assertEqual(states[b.name]['auto_delete']['status'], 'deleted')
        self.assertEqual(self.client.post('/api/extraction/reset').status_code, 200)

    def test_stop_after_unpack_before_publication(self):
        path = self.archive('a.zip', {'one': 'one'})
        reached = threading.Event()
        resume = threading.Event()
        original = guard.publish
        def wait_for_stop(*args):
            reached.set()
            resume.wait(5)
            original(*args)
        with patch.object(guard, 'publish', wait_for_stop):
            tasks = self.submit(path)
            try:
                self.assertTrue(reached.wait(5))
                self.client.post('/api/extraction/stop')
            finally:
                resume.set()
            state = self.wait(tasks)[path.name]
        self.assertEqual(state['status'], 'stopped')
        self.assertTrue(path.exists())
        self.assertFalse((self.dest / 'one').exists())

    def test_stop_while_verifying_prevents_delete(self):
        path = self.archive('a.zip', {'one': 'one'})
        original = app._verify_extracted_output
        def verify(*args):
            original(*args)
            app.app.test_client().post('/api/extraction/stop')
        with patch.object(app, '_verify_extracted_output', verify):
            status = self.wait(self.submit(path))[path.name]
        self.assertEqual(status['auto_delete']['status'], 'skipped')
        self.assertTrue(path.exists())

    def test_late_collision_does_not_replace_or_leave_partial_output(self):
        path = self.archive('a.zip', {'one': 'one', 'two': 'two'})
        called = []
        link = os.link
        def compete(source, dest, **kwargs):
            called.append(dest)
            if len(called) == 2:
                (self.dest / dest).write_text('somebody else')
            link(source, dest, **kwargs)
        with patch.object(os, 'link', compete):
            state = self.wait(self.submit(path))[path.name]
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(len(called), 2)
        self.assertFalse((self.dest / called[0]).exists())
        self.assertEqual((self.dest / called[1]).read_text(), 'somebody else')
        self.assertTrue(path.exists())

    def test_destination_links_blocked_in_both_modes(self):
        target = self.root / 'keep'
        target.mkdir()
        other = target / 'saved'
        other.write_text('keep')
        (self.dest / 'link').symlink_to(target)
        os.link(other, self.dest / 'hard')
        for member in ('link/new', 'hard'):
            archive = self.archive('a.zip', {member: 'changed'})
            for native in (False, True):
                with patch.object(app, 'NATIVE_FNOS', native):
                    ok, _ = app.validate_archive_entries(str(archive), output_dir=str(self.dest))
                    self.assertFalse(ok)
            self.assertEqual(self.wait(self.submit(archive))[archive.name]['status'], 'failed')
        self.assertEqual(other.read_text(), 'keep')
        self.assertFalse((target / 'new').exists())

    def test_limits_and_reserve_keep_source(self):
        path = self.archive('many.zip', {'a': 'one', 'b': 'two'})
        for attr, value in [('MAX_ENTRIES', 1), ('MAX_BYTES', 5), ('RESERVE', 2**62)]:
            with self.subTest(attr=attr), patch.object(guard, attr, value):
                state = self.wait(self.submit(path))[path.name]
                self.assertEqual(state['status'], 'failed')
                self.assertTrue(path.exists())
                self.assertEqual(list(self.dest.iterdir()), [])

    def test_actual_result_checked_independently_of_archive_header(self):
        path = self.archive('a.zip', {'small': 's'})
        def oversized(_, stage, *args):
            Path(stage, 'small').write_bytes(b'exceeds')
            return True, 'ok'
        with patch.object(app, '_unpack', oversized), patch.object(guard, 'MAX_BYTES', 3):
            state = self.wait(self.submit(path))[path.name]
        self.assertEqual(state['status'], 'failed')
        self.assertTrue(path.exists())
        self.assertFalse((self.dest / 'small').exists())

    def test_tar_real_unpack_and_verification(self):
        path = self.root / 'a.tar.gz'
        with tarfile.open(path, 'w:gz') as tar:
            info = tarfile.TarInfo('dir/item')
            info.size = 3
            tar.addfile(info, io.BytesIO(b'abc'))
        result = self.wait(self.submit(path))[path.name]
        self.assertEqual(result.get('auto_delete'), {'status': 'deleted'}, result)
        self.assertEqual((self.dest / 'dir/item').read_bytes(), b'abc')

    @unittest.skipUnless(shutil.which('7z'), '7z not installed')
    def test_raw_xz_stream_without_path_is_kept_if_unverifiable(self):
        path = self.root / 'item.xz'
        path.write_bytes(lzma.compress(b'content'))
        status = self.wait(self.submit(path))[path.name]
        self.assertEqual(status['status'], 'success', status)
        self.assertEqual(status['auto_delete']['status'], 'skipped')
        self.assertTrue(path.exists())
        self.assertEqual((self.dest / 'item').read_bytes(), b'content')

    @unittest.skipUnless(shutil.which('7z'), '7z not installed')
    def test_7z_real_unpack_and_verification(self):
        (self.root / 'input').write_text('abc')
        path = self.root / 'a.7z'
        subprocess.run(['7z', 'a', str(path), 'input'], cwd=self.root, capture_output=True, check=True)
        state = self.wait(self.submit(path))[path.name]
        self.assertEqual(state.get('auto_delete'), {'status': 'deleted'}, state)
        self.assertEqual((self.dest / 'input').read_text(), 'abc')

    def test_bounded_output_and_cancel_timeout(self):
        cmd = [sys.executable, '-c', 'import sys;sys.stdout.write("x"*300000);sys.stderr.write("y"*400000)']
        result = guard.run_tool(cmd, 5)
        self.assertEqual(len(result.stderr), guard.TAIL)
        self.assertEqual(len(result.stdout), guard.TAIL)
        with patch.object(guard, 'MAX_LISTING', 1000), self.assertRaises(guard.GuardError):
            guard.run_tool(cmd, 5, listing=True)
        with self.assertRaises(subprocess.TimeoutExpired):
            guard.run_tool([sys.executable, '-c', 'import time;time.sleep(8)'], 0.1)
