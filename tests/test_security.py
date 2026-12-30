import io
import json
import tarfile
import tempfile
import unittest
import zipfile
import os
from pathlib import Path
from unittest.mock import Mock, patch

import app as app_module


class SecurityTests(unittest.TestCase):
    def setUp(self):
        # Some routing tests replace Thread.start, so their batches never drain.
        batches = patch.object(app_module, 'active_batches', set())
        batches.start()
        self.addCleanup(batches.stop)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name).resolve()
        app_module.ALLOWED_ROOT = self.root
        app_module.DEFAULT_MOUNT_PATH = str(self.root)
        app_module.PASSWORD_DICT_FILE = self.root / 'data' / 'passwords.enc'
        app_module.PASSWORD_CACHE_FILE = self.root / 'data' / 'password_cache.enc'
        app_module.PASSWORD_ENCRYPTION_KEY_FILE = self.root / 'data' / 'passwords.key'
        app_module.PASSWORD_DICT = ['secret-one']
        app_module.PASSWORD_SUCCESS_CACHE = {'archive.zip': 'secret-two'}
        app_module.app.config.update(TESTING=True)
        self.client = app_module.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_preview_and_execute_folder_and_child(self):
        folder = self.root / '样例.样例'
        folder.mkdir()
        child = folder / '样例.样例.tar.gz'
        child.write_bytes(b'original')
        payload = dict(files=[str(child)], folders=[str(folder)], mode='replace',
                       options=dict(find_text='样例', replace_text='记录', replace_scope='full_name'))
        preview = self.client.post('/api/rename', json=dict(payload, preview=True)).json
        self.assertEqual(preview['count'], 2)
        self.assertEqual(child.read_bytes(), b'original')
        result = self.client.post('/api/rename', json=payload).json
        self.assertEqual(preview['preview'], result['renamed'])
        dest = self.root / '记录.记录' / '记录.记录.tar.gz'
        self.assertEqual(result['renamed'][1]['new_path'], str(dest))
        self.assertEqual(dest.read_bytes(), b'original')

    def test_folder_suffix_and_extension(self):
        folder = self.root / '项目.01'
        folder.mkdir()
        payload = dict(folders=[str(folder)], mode='replace',
                       options=dict(find_text='01', replace_text='02', replace_scope='extension'))
        self.assertEqual(self.client.post('/api/rename', json=payload).json['count'], 0)
        payload.update(mode='add', options=dict(add_text='完'))
        self.assertEqual(self.client.post('/api/rename', json=payload).json['count'], 1)
        self.assertTrue((self.root / '项目.01完').is_dir())

    def test_rename_conflicts_and_root_blocked(self):
        for name in ['A', 'B', 'B1']:
            (self.root / name).mkdir()
        payload = dict(folders=[str(self.root / n) for n in ['A', 'B']], mode='add',
                       options=dict(add_text='1'))
        for preview in [True, False]:
            self.assertEqual(self.client.post('/api/rename', json=dict(payload, preview=preview)).status_code, 400)
            self.assertTrue((self.root / 'A').is_dir())
        payload['folders'] = [str(self.root)]
        self.assertEqual(self.client.post('/api/rename', json=payload).status_code, 403)
        payload.update(folders=[str(self.root / 'A')], options=dict(add_text='/escape'))
        self.assertEqual(self.client.post('/api/rename', json=payload).status_code, 400)

    def test_rename_failure_restores_previous_changes(self):
        for name in ['A', 'B']:
            (self.root / name).mkdir()
        payload = dict(folders=[str(self.root / n) for n in ['A', 'B']], mode='add',
                       options=dict(add_text='1'))
        rename = app_module._rename_exclusive

        def fail_second(source, target):
            if source.name == 'B':
                raise PermissionError('denied')
            rename(source, target)

        with patch.object(app_module, '_rename_exclusive', side_effect=fail_second):
            self.assertEqual(self.client.post('/api/rename', json=payload).status_code, 409)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['A', 'B'])

    def test_api_is_available_without_token(self):
        response = self.client.get('/api/config')
        self.assertEqual(response.status_code, 200)

    def test_gateway_requires_an_authenticated_administrator(self):
        with patch.object(app_module, 'GATEWAY_SOCKET', '/gateway/fnos-extractor.sock'):
            for headers in [
                {},
                {'X-Trim-Userid': '1001', 'X-Trim-Isadmin': 'false'},
                {'X-Trim-Isadmin': 'true'},
            ]:
                with self.subTest(headers=headers):
                    self.assertEqual(self.client.get('/api/config', headers=headers).status_code, 403)

            admin = {'X-Trim-Userid': '1000', 'X-Trim-Isadmin': 'true'}
            self.assertEqual(self.client.get('/api/config', headers=admin).status_code, 200)
            self.assertEqual(self.client.post('/api/directories', json={}, headers=admin).status_code, 403)
            admin['X-FNOS-Extractor-Request'] = '1'
            self.assertEqual(self.client.post('/api/directories', json={}, headers=admin).status_code, 200)

    def test_native_fpk_checks_grants_and_read_write_separately(self):
        with tempfile.TemporaryDirectory() as outside:
            parent = Path(outside).resolve()
            granted = parent / 'granted'
            granted.mkdir()
            other = parent / 'granted-sibling'
            other.mkdir()
            access = Mock(roots=(granted,))
            access.allowed.side_effect = lambda paths, permission: set(paths) if permission == 'readable' else set()

            with patch.object(app_module, 'NATIVE_FNOS', True), patch.object(app_module, '_nas_access', return_value=access):
                self.assertEqual(app_module._resolve_allowed_path(granted), str(granted))
                self.assertEqual(app_module._resolve_allowed_path('/workspace'), str(self.root))
                with self.assertRaisesRegex(app_module.APIError, '授权'):
                    app_module._resolve_allowed_path(other)
                with self.assertRaisesRegex(app_module.APIError, '权限不足'):
                    app_module._resolve_allowed_path(granted / 'new', permission='writable')

    def test_native_extract_checks_only_the_destination_for_the_selected_mode(self):
        with tempfile.TemporaryDirectory() as outside:
            granted = Path(outside).resolve()
            archive = granted / 'source.zip'
            archive.touch()
            ignored = granted / 'unused-extracted'
            access = Mock(roots=(granted,), uid=1000)
            access.allowed.side_effect = lambda paths, permission: {
                path for path in paths if path in {str(granted), str(archive)}
            }
            with (
                patch.object(app_module, 'NATIVE_FNOS', True),
                patch.object(app_module, '_nas_access', return_value=access),
                patch.object(app_module.threading, 'Thread') as thread,
            ):
                for mode, expected in (
                    ('to_current', granted),
                    ('to_same_name', granted / 'source'),
                ):
                    with self.subTest(mode=mode):
                        response = self.client.post('/api/extract', json={
                            'archives': [str(archive)],
                            'extract_mode': mode,
                            'extract_to': str(ignored),
                        })
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(list(response.json['extract_dirs'].values()), [str(expected)])
                        self.assertEqual(thread.call_args.kwargs['args'][2], str(expected))
                access.allowed.side_effect = lambda paths, permission: set(paths) if permission == 'readable' else set()
                denied = self.client.post('/api/extract', json={
                    'archives': [str(archive)],
                    'extract_mode': 'to_specified',
                    'extract_to': str(ignored),
                })
                self.assertEqual(denied.status_code, 403)
                self.assertIn('写入权限不足', denied.json['error'])
                self.assertFalse(ignored.exists())

    def test_scan_rejects_path_outside_mount_root(self):
        response = self.client.post(
            '/api/scan',
            json={'path': '/', 'include_subdirs': False, 'scan_mode': 'all'},
        )
        self.assertEqual(response.status_code, 403)

    def test_scan_includes_empty_folders_and_reports_matched_sizes_only_when_recursive(self):
        populated = self.root / 'populated'
        populated.mkdir()
        (self.root / 'empty').mkdir()
        (populated / 'example.txt').write_bytes(b'x' * 1536)

        for recursive in (False, True):
            with self.subTest(recursive=recursive):
                response = self.client.post('/api/scan', json={
                    'path': str(self.root),
                    'scan_mode': 'all',
                    'include_subdirs': recursive,
                })
                self.assertEqual(response.status_code, 200)
                result = response.json
                folders = {item['name']: item for item in result['folders']}
                self.assertEqual(set(folders), {'empty', 'populated'})
                self.assertEqual(folders['populated']['size'], 1536 if recursive else None)
                self.assertEqual(folders['empty']['count'], 0 if recursive else None)
                self.assertEqual(len(result['archives']), int(recursive))

        child = self.client.post('/api/scan', json={'path': str(populated), 'scan_mode': 'all'})
        self.assertEqual(child.json['scan_parent'], str(self.root))
        self.assertEqual(child.json['archives'][0]['size'], 1536)

    def test_symlink_escape_is_rejected(self):
        outside = Path(self.temp_dir.name).parent
        link = self.root / 'outside-link'
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):
            self.skipTest('当前平台不支持符号链接')
        with self.assertRaises(app_module.APIError):
            app_module._resolve_allowed_path(link, must_exist=True, kind='dir')

    def test_password_endpoints_never_return_plaintext(self):
        response = self.client.get('/api/passwords')
        payload = response.get_json()
        self.assertEqual(payload, {'passwords': [], 'count': 1})
        self.assertNotIn('secret-one', response.get_data(as_text=True))

        response = self.client.get('/api/password-cache')
        payload = response.get_json()
        self.assertEqual(payload, {'cache': {}, 'count': 1})
        self.assertNotIn('secret-two', response.get_data(as_text=True))

    def test_password_files_are_encrypted(self):
        app_module._save_encrypted_json(app_module.PASSWORD_DICT_FILE, ['secret-one'])
        raw = app_module.PASSWORD_DICT_FILE.read_bytes()
        self.assertNotIn(b'secret-one', raw)
        self.assertEqual(app_module._load_encrypted_json(app_module.PASSWORD_DICT_FILE, []), ['secret-one'])

    def test_password_command_logging_is_redacted(self):
        rendered = app_module._redact_command(['unzip', '-P', 'secret-one', 'archive.zip'])
        self.assertNotIn('secret-one', rendered)
        rendered = app_module._redact_command(['7z', 'x', '-psecret-two', 'archive.7z'])
        self.assertNotIn('secret-two', rendered)

    def test_zip_slip_is_rejected(self):
        archive_path = self.root / 'evil.zip'
        with zipfile.ZipFile(archive_path, 'w') as archive:
            archive.writestr('../escaped.txt', 'blocked')
        safe, message = app_module.validate_archive_entries(str(archive_path))
        self.assertFalse(safe)
        self.assertIn('不安全条目', message)

    def test_normal_zip_is_accepted(self):
        archive_path = self.root / 'safe.zip'
        with zipfile.ZipFile(archive_path, 'w') as archive:
            archive.writestr('folder/file.txt', 'safe')
        safe, message = app_module.validate_archive_entries(str(archive_path))
        self.assertTrue(safe, message)

    def test_auto_delete_option_requires_a_boolean_before_queueing(self):
        source = self.root / 'sample.zip'
        source.touch()
        payload = {'archives': [str(source)], 'extract_mode': 'to_current'}

        with patch.object(app_module.threading, 'Thread') as thread:
            for value in ('false', 'true', 0, 1, None, [], {}):
                with self.subTest(value=value):
                    response = self.client.post('/api/extract', json=dict(payload, auto_delete_success=value))
                    self.assertEqual(response.status_code, 400)
                    self.assertIn('auto_delete_success', response.json['error'])
                    thread.assert_not_called()

            for options, expected in (({}, False), ({'auto_delete_success': False}, False),
                                      ({'auto_delete_success': True}, True)):
                response = self.client.post('/api/extract', json=dict(payload, **options))
                self.assertEqual(response.status_code, 200)
                self.assertIs(thread.call_args.kwargs['kwargs']['auto_delete_success'], expected)

    def test_auto_delete_checks_source_and_output_after_extraction(self):
        for case, expected in (
            ('verified', 'deleted'),
            ('missing_output', 'skipped'),
            ('wrong_contents', 'skipped'),
            ('source_changed', 'skipped'),
            ('multipart', 'skipped'),
            ('delete_denied', 'failed'),
            ('disabled', None),
            ('extraction_failed', None),
        ):
            with self.subTest(case=case):
                folder = self.root / case
                folder.mkdir()
                source = folder / 'sample.zip'
                dest = folder / 'output'
                volume = folder / 'sample.z01'
                if case == 'multipart':
                    volume.touch()
                with zipfile.ZipFile(source, 'w') as archive:
                    archive.writestr('file.txt', b'expected')

                def extract_fixture(*args, **kwargs):
                    if case == 'extraction_failed':
                        return False, '解压失败'
                    if case != 'missing_output':
                        content = b'mismatch' if case == 'wrong_contents' else b'expected'
                        (dest / 'file.txt').write_bytes(content)
                    if case == 'source_changed':
                        source.write_bytes(b'a new archive at the same path')
                    return True, '解压成功'

                remove = app_module.os.remove

                def remove_fixture(path):
                    if Path(path) == source and case == 'delete_denied':
                        raise PermissionError('权限不足')
                    remove(path)

                with (
                    patch.object(app_module, 'extraction_status', {}),
                    patch.dict(app_module.extraction_control, stop=False, pause=False),
                    patch.object(app_module, 'extract_archive', side_effect=extract_fixture),
                    patch.object(app_module.os, 'remove', side_effect=remove_fixture),
                ):
                    app_module.process_extraction_task(
                        'test', str(source), str(dest), app_module.extraction_concurrency_limiter,
                        auto_delete_success=case != 'disabled',
                    )
                    status = self.client.get('/api/status').json['test']
                self.assertEqual(status['status'], 'failed' if case == 'extraction_failed' else 'success')
                self.assertEqual(status.get('auto_delete', {}).get('status'), expected)
                self.assertEqual(source.exists(), expected != 'deleted')
                if case == 'multipart':
                    self.assertTrue(volume.exists())
                if case == 'delete_denied':
                    self.assertIn('权限不足', status['auto_delete']['message'])

    def test_windows_absolute_zip_path_is_rejected(self):
        archive_path = self.root / 'windows-evil.zip'
        with zipfile.ZipFile(archive_path, 'w') as archive:
            archive.writestr('C:\\Windows\\escaped.txt', 'blocked')
        safe, message = app_module.validate_archive_entries(str(archive_path))
        self.assertFalse(safe)
        self.assertIn('绝对路径', message)

    def test_tar_link_is_rejected(self):
        archive_path = self.root / 'evil.tar'
        with tarfile.open(archive_path, 'w') as archive:
            info = tarfile.TarInfo('link')
            info.type = tarfile.SYMTYPE
            info.linkname = '../../escaped.txt'
            archive.addfile(info)
        safe, message = app_module.validate_archive_entries(str(archive_path))
        self.assertFalse(safe)
        self.assertIn('链接', message)


if __name__ == '__main__':
    unittest.main()
