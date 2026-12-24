"""Starting the registered window, at login and by command, and registrations read after a restart."""
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import socket
import subprocess
import sys
import threading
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
        self.addCleanup(self.close, self.port)

    def close(self, port):
        """Stop a window that a failed test left open, whichever repository it is for."""
        for repo in (self.repo_dir, os.path.join(self.box, 'other'), self.box):
            with suppress(extension.GitError):
                extension._stop(repo, port)

    def command(self, action, repo=None, folder=None):
        """The command for one repository, the test's own by default, or given no path in the folder it runs in."""
        selected = [] if repo is None and folder else ['-C', self.repo_dir if repo is None else repo]
        return subprocess.run([sys.executable, BIN, 'extension', action, *selected, '--port', str(self.port)],
                              cwd=folder or self.box, capture_output=True, text=True, timeout=30)

    def passes(self, action, repo=None, folder=None):
        result = self.command(action, repo, folder)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def refuses(self, action, reason, repo=None, folder=None):
        result = self.command(action, repo, folder)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(reason, result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def assertClosed(self):
        with socket.socket() as sock:
            self.assertNotEqual(sock.connect_ex(('127.0.0.1', self.port)), 0, 'a window runs')


class Start(Registered):
    def test_starting_a_window_that_already_runs_succeeds(self):
        self.passes('install')
        self.assertIn('started', self.passes('start').stdout)
        self.assertIn('already running', self.passes('start').stdout)
        self.passes('stop')
        self.assertClosed()

    def test_start_refuses_what_replaced_the_registered_checkout(self):
        self.passes('install')
        os.rename(self.repo_dir, os.path.join(self.box, 'original'))
        self.repo()
        self.refuses('start', 'the registered checkout has been replaced')
        self.refuses('stop', 'the registered checkout has been replaced', 'repo/')
        shutil.rmtree(self.repo_dir)
        os.mkdir(self.repo_dir)
        self.git(self.box, 'init', '-q')               # the folder now belongs to the repository around it
        self.refuses('start', 'another path or port')
        self.assertClosed()

    def test_start_refuses_a_repository_or_port_other_than_the_registered_one(self):
        self.passes('install')
        self.refuses('start', 'another path or port', self.repo('other'))
        self.assertClosed()
        self.port = 1
        self.refuses('start', 'another path or port')

    def test_a_window_left_from_an_earlier_checkout_does_not_count_as_running(self):
        def new_git_directory():
            shutil.rmtree(os.path.join(self.repo_dir, '.git'))
            self.git(self.repo_dir, 'init', '-q')

        def new_checkout():
            os.rename(self.repo_dir, os.path.join(self.box, 'original'))
            self.repo()
            self.passes('remove')
            self.passes('install')

        self.passes('install')
        for change in (new_git_directory, new_checkout):
            with self.subTest(change=change.__name__):
                self.passes('start')
                change()
                self.refuses('start', 'stop any earlier GUI')
                self.passes('stop')
                self.assertIn('started', self.passes('start').stdout)
                self.assertIn('already running', self.passes('start').stdout)
                self.passes('stop')

    def test_a_window_from_another_version_does_not_count_as_running(self):
        self.assertFalse(extension._running(self.repo_dir, self.port), 'nothing is open yet')
        self.passes('start')
        self.assertTrue(extension._running(self.repo_dir, self.port))
        with patch.object(extension, 'VERSION', '0'):
            self.assertFalse(extension._running(self.repo_dir, self.port))

    def test_start_needs_no_registration(self):
        self.passes('start')
        self.passes('stop')
        self.assertClosed()

    def test_start_and_stop_fail_when_something_else_answers_on_the_port(self):
        class Answers(BaseHTTPRequestHandler):
            def do_GET(self):
                self.wfile.write(self.server.answer)

            do_POST = do_GET

            def log_message(self, format, *args):
                pass

        self.passes('install')
        with HTTPServer(('127.0.0.1', self.port), Answers) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                for server.answer in (b'', b'ready\r\n', b'HTTP/1.0 200 OK\r\n\r\n{"menu": 1}',
                                      b'HTTP/1.0 200 OK\r\nX-Telonion-Window: 1\r\n\r\n{"menu": 1}'):
                    with self.subTest(answer=server.answer):
                        self.refuses('start', 'the GUI could not start')
                        self.refuses('stop', 'the GUI ')
            finally:
                server.shutdown()
                thread.join()

    def test_a_damaged_registration_is_refused(self):
        self.passes('install')
        whole = json.loads(self.manifest.read_text())
        command = whole['run']['command']
        for run in (None, [], {}, dict(whole['run'], command=None), dict(whole['run'], command='telonion'),
                    dict(whole['run'], command=command[-5:]), dict(whole['run'], verbs=None)):
            self.manifest.write_text(json.dumps(dict(whole, run=run)))
            for action in ('start', 'stop', 'run'):
                with self.subTest(run=run, action=action):
                    self.refuses(action, 'is not valid')
        self.assertClosed()


class Stop(Registered):
    def test_stop_accepts_the_paths_that_start_does(self):
        source = os.path.join(self.repo_dir, 'src')
        os.mkdir(source)
        os.symlink(self.repo_dir, os.path.join(self.box, 'link'))
        other_case = [('REPO', None)] if os.path.isdir(os.path.join(self.box, 'REPO')) else []
        for registered in (True, False):
            self.passes('install' if registered else 'remove')
            for repo, folder in [('repo/', None), ('link/src', None), (None, source)] + other_case:
                with self.subTest(registered=registered, repo=repo, folder=folder):
                    self.assertIn('started', self.passes('start', repo, folder).stdout)
                    self.passes('stop', repo, folder)
                    self.assertClosed()

    def test_stop_finds_a_moved_checkout_by_its_old_path(self):
        os.symlink(self.box, os.path.join(self.box, 'link'))
        self.passes('install')
        self.passes('start')
        os.rename(self.repo_dir, os.path.join(self.box, 'moved'))
        self.refuses('stop', 'another path or port', 'moved')
        self.passes('stop', 'link/repo/')
        self.assertClosed()

    def test_stop_reaches_a_window_by_its_own_path_whatever_is_there_now(self):
        self.repo_dir = self.repo('work/app')
        work = os.path.dirname(self.repo_dir)

        def folder_above_became_a_link():
            os.rename(work, work + '-moved')
            os.symlink(work + '-moved', work)

        def folder_belongs_to_the_repository_around_it():
            shutil.rmtree(os.path.join(self.repo_dir, '.git'))
            self.git(self.box, 'init', '-q')

        for change in (folder_above_became_a_link, folder_belongs_to_the_repository_around_it):
            with self.subTest(change=change.__name__):
                if os.path.islink(work):
                    os.unlink(work)
                    os.rename(work + '-moved', work)
                self.passes('start')
                change()
                self.passes('stop')
                self.assertClosed()

    def test_stop_leaves_the_window_open_for_any_other_path(self):
        other = self.repo('other')
        os.mkdir(os.path.join(other, 'src'))
        os.symlink(os.path.join(other, 'src'), os.path.join(self.repo_dir, 'link'))
        for registered in (True, False):
            self.passes('install' if registered else 'remove')
            self.assertIn('started', self.passes('start').stdout)
            for repo, folder in ((other, None), (os.path.join(self.repo_dir, 'link', '..'), None), (None, self.box),
                                 ('repo/gone', None), ('', self.repo_dir)):
                with self.subTest(registered=registered, repo=repo, folder=folder):
                    self.refuses('stop', 'Telonion: ', repo, folder)
                    self.assertTrue(extension._running(self.repo_dir, self.port))
            self.passes('stop')


    def test_stop_from_a_deleted_folder_needs_the_full_path(self):
        def stop(*selected):
            folder = os.path.join(self.box, 'deleted')
            os.mkdir(folder)
            return subprocess.run(['/bin/sh', '-c', 'rmdir "$PWD" && exec "$@"', 'sh', sys.executable, BIN, 'extension',
                                   'stop', *selected, '--port', str(self.port)],
                                  cwd=folder, capture_output=True, text=True, timeout=30)

        self.passes('install')
        self.passes('start')
        for selected in ((), ('-C', 'src')):
            self.assertIn('another path or port', stop(*selected).stderr)
        self.passes('remove')
        os.rename(self.repo_dir, os.path.join(self.box, 'moved'))
        os.mkdir(self.repo_dir)
        result = stop('-C', self.repo_dir)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertClosed()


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
        self.passes('start')
        self.passes('stop')
        self.assertClosed()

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
        self.assertIn('already running', self.passes('start').stdout)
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
