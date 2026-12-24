"""The login item that starts the registered window, and registrations read after a restart."""
import json
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch

from _helpers import BIN, Box
from telonion import extension


class Registered(Box):
    def setUp(self):
        super().setUp()
        self.words('quokka\n')
        self.repo_dir = self.repo()
        self.commit(self.repo_dir, {'notes.txt': 'ready\n'})
        os.environ.pop('LOCALMODELS_STATE', None)      # the hub's own folder, under this test's home
        self.manifest = Path(self.box, 'Library/Application Support/LocalModels/extensions/telonion.json')
        self.item = Path(self.box, 'Library/LaunchAgents/com.haedolabs.telonion.plist')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.port = sock.getsockname()[1]

    def command(self, action, repo=None):
        return subprocess.run([sys.executable, BIN, 'extension', action, '-C', repo or self.repo_dir,
                               '--port', str(self.port)], cwd=self.box, capture_output=True, text=True, timeout=30)

    def passes(self, action, repo=None):
        result = self.command(action, repo)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result


class Restart(Registered):
    def created(self):
        """The repository's directory as the file system describes it, where that includes its creation time."""
        info = os.stat(self.repo_dir)
        if not getattr(info, 'st_birthtime', None):
            self.skipTest('no creation time is available here')
        return info

    def test_stop_accepts_a_device_number_changed_by_a_restart(self):
        info = self.created()
        self.passes('install')
        manifest = json.loads(self.manifest.read_text())
        manifest['repository']['device'] = info.st_dev + 2
        self.manifest.write_text(json.dumps(manifest))
        self.addCleanup(extension._stop, self.repo_dir, self.port)
        self.passes('start')
        self.passes('stop')
        with socket.socket() as sock:
            self.assertNotEqual(sock.connect_ex(('127.0.0.1', self.port)), 0, 'the window still runs')

    def test_install_is_the_same_registration_after_a_restart(self):
        info = self.created()
        first = extension._manifest(self.repo_dir, self.port)
        moved = type('Info', (), dict(st_dev=info.st_dev + 2, st_ino=info.st_ino, st_birthtime=info.st_birthtime))
        with patch.object(extension.os, 'stat', return_value=moved):
            self.assertEqual(extension._manifest(self.repo_dir, self.port), first)

    def test_another_directory_is_still_a_replacement(self):
        same = dict(inode=7, birth=1.5)
        self.assertTrue(extension._same_directory(dict(same, device=1), same))
        self.assertFalse(extension._same_directory(dict(inode=8, birth=1.5), same))
        self.assertFalse(extension._same_directory(dict(inode=7, birth=2.5), same))
        self.assertFalse(extension._same_directory(dict(inode=7), same))
        self.assertFalse(extension._same_directory('7', same))

    def test_without_a_creation_time_the_device_still_counts(self):
        for birth in (None, 0.0):
            info = type('Info', (), dict(st_dev=1, st_ino=7, st_birthtime=birth))
            with patch.object(extension.os, 'stat', return_value=info):
                now = extension._directory_identity(self.repo_dir)
            self.assertTrue(extension._same_directory(dict(now), now))
            self.assertFalse(extension._same_directory(dict(now, device=2), now))
            self.assertFalse(extension._same_directory(dict(inode=7, device=1), now))


@unittest.skipUnless(sys.platform == 'darwin', 'login items are macOS launch agents')
class Login(Registered):
    def login(self):
        """The login item's own command, with what launchd gives it: none of the shell's settings."""
        item = plistlib.loads(self.item.read_bytes())
        env = dict(item['EnvironmentVariables'], HOME=self.box, GIT_CONFIG_GLOBAL=os.environ['GIT_CONFIG_GLOBAL'])
        process = subprocess.Popen(item['ProgramArguments'], cwd='/', env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)

        def close():
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)
            process.stdout.close()

        self.addCleanup(close)
        return process

    def assertNothingStarts(self):
        process = self.login()
        self.assertEqual(process.stdout.readline(), '')
        self.assertNotEqual(process.wait(timeout=10), 0)

    def test_install_adds_a_login_item_that_starts_the_window(self):
        for _ in range(2):
            self.assertIn('starts at each login', self.passes('install').stdout)
        self.assertEqual(self.item.stat().st_mode & 0o777, 0o600)
        item = plistlib.loads(self.item.read_bytes())
        self.assertIs(item['RunAtLoad'], True)
        self.assertNotIn('KeepAlive', item, 'a stopped window must stay stopped')
        process = self.login()
        self.assertIn(f':{self.port}/', process.stdout.readline())
        self.passes('stop')
        self.assertEqual(process.wait(timeout=10), 0)
        self.assertTrue(self.item.exists(), 'stopping the window is not unregistering it')

    def test_the_login_item_starts_nothing_for_a_replacement_checkout(self):
        self.passes('install')
        os.rename(self.repo_dir, os.path.join(self.box, 'original'))
        self.repo()
        self.assertNothingStarts()

    def test_the_login_item_starts_nothing_without_its_registration(self):
        self.passes('install')
        self.manifest.unlink()
        self.assertNothingStarts()
        manifest = extension._manifest(self.repo('other'), self.port)
        self.manifest.write_text(json.dumps(manifest))
        self.assertNothingStarts()

    def test_the_login_item_finds_the_git_that_registered_it(self):
        git = Path(self.box, 'tools/git')
        git.parent.mkdir()
        git.write_text(f'#!/bin/sh\nexec {shlex.quote(shutil.which("git"))} "$@"\n')
        git.chmod(0o700)
        os.environ['PATH'] = str(git.parent) + os.pathsep + os.environ['PATH']
        self.passes('install')
        path = plistlib.loads(self.item.read_bytes())['EnvironmentVariables']['PATH']
        self.assertEqual(shutil.which('git', path=path), str(git))

    def test_remove_takes_the_login_item_out(self):
        self.passes('install')
        self.passes('remove')
        self.assertFalse(self.item.exists())
        self.assertFalse(self.manifest.exists())
        self.passes('remove')

    def test_remove_finishes_when_only_the_login_item_is_left(self):
        self.passes('install')
        self.manifest.unlink()
        self.passes('remove')
        self.assertFalse(self.item.exists())

    def test_install_completes_an_earlier_registration(self):
        self.passes('install')
        current = self.item.read_bytes()
        self.item.unlink()
        self.passes('install')
        self.assertEqual(self.item.read_bytes(), current)
        earlier = plistlib.loads(current)
        earlier['ProgramArguments'][0] = '/opt/earlier/bin/python3'
        self.item.write_bytes(plistlib.dumps(earlier))
        self.passes('install')
        self.assertEqual(self.item.read_bytes(), current)

    def test_a_login_item_that_cannot_be_written_is_reported(self):
        self.item.parent.parent.mkdir(exist_ok=True)
        self.item.parent.write_text('')
        result = self.command('install')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('its login item could not be written', result.stderr)
        self.item.parent.unlink()
        self.passes('install')
        self.assertTrue(self.item.exists())

    def test_a_refused_registration_keeps_the_login_item(self):
        self.passes('install')
        before = self.item.read_bytes()
        self.assertNotEqual(self.command('install', self.repo('other')).returncode, 0)
        self.assertEqual(self.item.read_bytes(), before)

    def test_another_state_folder_leaves_the_login_item_alone(self):
        self.passes('install')
        before = self.item.read_bytes()
        other = self.repo('other')
        with patch.dict(os.environ, LOCALMODELS_STATE=os.path.join(self.box, 'hub')):
            self.assertNotIn('login', self.passes('install', other).stdout)
            self.assertEqual(self.item.read_bytes(), before)
            self.passes('remove', other)
        self.assertEqual(self.item.read_bytes(), before)

    def test_any_spelling_of_the_hubs_state_folder_reaches_the_login_item(self):
        linked = Path(self.box, 'linked')
        linked.symlink_to(self.manifest.parents[1])
        for state in ('~/Library/Application Support/LocalModels',
                      self.manifest.parents[1] / '../LocalModels', linked):
            with self.subTest(state=state):
                self.passes('install')
                with patch.dict(os.environ, LOCALMODELS_STATE=str(state)):
                    self.passes('remove')
                self.assertFalse(self.manifest.exists())
                self.assertFalse(self.item.exists())

    def test_a_file_telonion_did_not_write_is_left_alone(self):
        self.item.parent.mkdir(parents=True)
        label = 'com.haedolabs.telonion'
        for data in (b'not a property list', plistlib.dumps({'Label': label}), plistlib.dumps([label]),
                     plistlib.dumps({'Label': label, 'ProgramArguments': [
                         1, 2, 'extension', '-C', 3, '--port', 4, 'run']}),
                     plistlib.dumps({'Label': label, 'ProgramArguments': [
                         '/usr/bin/python3', '/opt/other.py', 'extension', '-C', '/r', '--port', '31337', 'run']})):
            self.item.write_bytes(data)
            for action in ('install', 'remove'):
                result = self.command(action)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('Traceback', result.stderr)
            self.assertEqual(self.item.read_bytes(), data)
            self.assertFalse(self.manifest.exists())

    def test_a_named_pipe_is_left_alone_without_waiting_for_it(self):
        self.item.parent.mkdir(parents=True)
        os.mkfifo(self.item)
        for action in ('install', 'remove'):
            self.assertNotEqual(self.command(action).returncode, 0)
        self.assertTrue(self.item.is_fifo())

    def test_a_linked_login_item_is_left_alone(self):
        self.passes('install')
        kept = Path(self.box, 'kept.plist')
        os.rename(self.item, kept)
        self.item.symlink_to(kept)
        for action in ('install', 'remove'):
            self.assertNotEqual(self.command(action).returncode, 0)
        self.assertTrue(self.item.is_symlink())
        self.assertTrue(self.manifest.exists())


class Elsewhere(Registered):
    def test_no_login_item_off_macos(self):
        with patch.object(extension.sys, 'platform', 'linux'), patch('builtins.print'):
            extension.extension('install', self.repo_dir, self.port)
            self.assertTrue(self.manifest.exists())
            self.assertFalse(self.item.exists())
            extension.extension('remove', self.repo_dir, self.port)
        self.assertFalse(self.manifest.exists())


if __name__ == '__main__':
    unittest.main()
