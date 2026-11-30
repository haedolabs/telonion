"""The repository window and its hub extension, using temporary repositories and loopback only."""
import http.client
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import unittest
from urllib.parse import urlencode, urlsplit
from unittest.mock import patch

from _helpers import BIN, TOKEN, Box
from telonion import cli


class Window(Box):
    def setUp(self):
        super().setUp()
        self.words('quokka\n')
        self.repo_dir = self.repo('quokka-project')
        self.commit(self.repo_dir, {'notes.txt': 'ready\n'})
        self.state = Path(self.box, 'hub')
        os.environ['LOCALMODELS_STATE'] = str(self.state)

    def command(self, *args):
        return subprocess.run([sys.executable, BIN, *args], cwd=self.box, capture_output=True, text=True, timeout=20)

    def launch(self):
        process = subprocess.Popen([sys.executable, BIN, 'gui', '-C', self.repo_dir, '--port', '0', '--no-open'],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   cwd=self.box, text=True)

        def close():
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)
            process.stdout.close()

        self.addCleanup(close)
        line = process.stdout.readline()
        self.assertIn('http://127.0.0.1:', line, 'the GUI did not start')
        self.port = urlsplit(line.split()[-1]).port
        self.origin = f'http://127.0.0.1:{self.port}'

    def request(self, path, fields=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=15)
        try:
            if fields is None:
                conn.request('GET', path, headers=headers or {})
            else:
                options = {'Content-Type': 'application/x-www-form-urlencoded', 'Origin': self.origin}
                options.update(headers or {})
                conn.request('POST', path, urlencode(fields), options)
            response = conn.getresponse()
            return response.status, response.read().decode('utf-8')
        finally:
            conn.close()

    def sections(self):
        status, page = self.request('/')
        self.assertEqual(status, 200)
        return tuple(re.search(fr'<section id="{name}".*?</section>', page, re.S)[0]
                     for name in ('blocked', 'permitted'))

    def menu(self):
        status, body = self.request(self.menu_path())
        self.assertEqual(status, 200)
        return json.loads(body)

    def menu_path(self):
        from telonion.extension import window_path
        return window_path(self.repo_dir) + '/menu'

    def test_gui_and_extension_default_to_port_31337(self):
        with patch('telonion.gui.serve', return_value=0) as serve:
            self.assertEqual(cli.main(['gui']), 0)
            serve.assert_called_once_with('.', 31337, True)
        self.assertEqual(self.command('extension', 'install', '-C', self.repo_dir).returncode, 0)
        manifest = json.loads((self.state / 'extensions/telonion.json').read_text())
        self.assertEqual(urlsplit(manifest['open']).port, 31337)
        self.assertEqual(urlsplit(manifest['menu']).port, 31337)

    def test_policy_shows_exceptions_without_revealing_list_entries_or_staged_files(self):
        self.words('quokka\n^Host or install code: composite-match$\nallow: wordlistexception\n')
        own = Path(self.repo_dir, '.git/info/telonion-words')
        own.write_text('publish-exact: "private exact entry"\n')
        self.git(self.repo_dir, 'config', '--add', 'telonion.allowCode', '<quokka>/Makefile')
        self.git(self.repo_dir, 'config', '--add', 'pushgate.allowCode', TOKEN)
        self.git(self.repo_dir, 'config', '--add', 'telonion.allowCode', 'composite-match')
        self.git(self.repo_dir, 'config', 'telonion.holdCredits', 'true')
        self.stage(self.repo_dir, {'draft.txt': 'quokka staged-only text\n'})
        self.launch()
        blocked, permitted = self.sections()
        self.assertIn('2 private-word patterns', blocked)
        self.assertIn('Credentials', blocked)
        self.assertIn('Credit lines', blocked)
        self.assertIn('Branch rewrites', blocked)
        self.assertIn('1 word-list exception', permitted)
        self.assertIn('1 exact directory exception', permitted)
        self.assertIn('&lt;[private]&gt;/Makefile', permitted)
        self.assertIn('[credential]', permitted)
        menu = self.menu()
        self.assertEqual(menu['menu'], 1)
        self.assertEqual([line['title'] for line in menu['lines']], ['Blocked', 'Permitted'])
        page = self.request('/')[1]
        for private in ('quokka', TOKEN, 'wordlistexception', 'private exact entry', 'composite-match', 'draft.txt', 'staged-only'):
            self.assertNotIn(private, page)
            self.assertNotIn(private, json.dumps(menu))
        self.assertNotIn('Makefile', json.dumps(menu))
        self.assertFalse(self.state.exists(), 'opening the GUI alone registered an extension')

    def test_policy_rereads_settings_and_withholds_permissions_when_a_selected_list_is_unavailable(self):
        self.git(self.repo_dir, 'config', 'pushgate.holdCredits', 'true')
        self.launch()
        self.assertIn('Credit lines', self.sections()[0])
        self.git(self.repo_dir, 'config', 'telonion.holdCredits', 'false')
        self.git(self.repo_dir, 'config', 'telonion.allowRewrite', 'true')
        self.git(self.repo_dir, 'config', 'telonion.checkCommits', 'false')
        blocked, permitted = self.sections()
        for line in ('Credit lines', 'Branch rewrites'):
            self.assertIn(line, permitted)
            self.assertNotIn(line, blocked)
        self.assertIn('Commits without a commit-hook inspection', permitted)
        self.words('include: missing-private-list\n')
        page = self.request('/')[1]
        self.assertIn('Policy unavailable', page)
        for hidden in ('missing-private-list', 'quokka-project', 'Branch rewrites', 'id="permitted"', 'Reveal terms'):
            self.assertNotIn(hidden, page)

    def test_destinations_move_between_columns_as_bindings_change_and_publish_approvals_are_counted(self):
        for name in ('release', 'other'):
            self.git(self.repo_dir, 'remote', 'add', name, self.bare(name + '.git'))
        target = 'cloudflare-pages/' + 'a' * 32 + '/example/preview/main'
        self.assertEqual(self.command('destination', '-C', self.repo_dir, '--publish', target).returncode, 0)
        stage = Path(self.repo_dir, 'stage')
        stage.mkdir()
        (stage / 'art.png').write_bytes(b'\x00sample')
        self.assertEqual(self.command('approve', '-C', self.repo_dir, '--directory', str(stage),
                                      '--destination', target, '--', 'art.png').returncode, 0)
        self.assertEqual(self.command('destination', '-C', self.repo_dir, '--release', 'release').returncode, 0)
        self.assertEqual(self.command('approve', '-C', self.repo_dir, 'release', 'notes.txt').returncode, 0)
        os.environ['GIT_DIR'] = self.bare('unrelated.git')
        self.launch()
        del os.environ['GIT_DIR']
        blocked, permitted = self.sections()
        self.assertIn('other (not approved)', blocked)
        self.assertIn('release (release destination)', permitted)
        self.assertIn('1 Git file approval', permitted)
        self.assertIn('1 publish destination approval', permitted)
        self.assertIn('1 binary file approval', permitted)
        self.assertNotIn('art.png', permitted)
        self.assertNotIn(target, permitted)
        self.git(self.repo_dir, 'remote', 'set-url', '--push', 'release', self.bare('changed.git'))
        blocked, permitted = self.sections()
        self.assertIn('release (endpoint changed)', blocked)
        self.assertNotIn('release (release destination)', permitted)
        self.assertNotIn('changed.git', blocked + permitted)
        self.assertEqual(self.command('destination', '-C', self.repo_dir, '--remove', 'release').returncode, 0)
        self.assertIn('release (approval withdrawn)', self.sections()[0])

    def test_the_page_and_hub_only_offer_views(self):
        self.launch()
        page = self.request('/')[1]
        for control in ('action="/check"', '<input', 'Last check', 'Check staged changes'):
            self.assertNotIn(control, page)
        if sys.platform == 'darwin':
            self.assertEqual(page.count('<button'), 1)
            self.assertIn('Reveal terms', page)
        else:
            self.assertNotIn('<button', page)
        for line in self.menu()['lines']:
            self.assertEqual(set(line['action']), {'open'})
            self.assertIn('id="' + line['action']['open'].split('#')[1] + '"', page)
        self.assertEqual(self.request('/check')[0], 404)
        self.assertEqual(self.request('/check', {'mode': 'live'})[0], 404)
        self.assertEqual(self.request('/stop', {})[0], 404)
        stop = self.menu_path().removesuffix('/menu') + '/stop'
        self.assertEqual(self.request(stop, {})[0], 403)
        self.assertEqual(self.request(stop, {}, {'Origin': 'https://example.invalid', 'X-Telonion-Control': 'stop'})[0], 403)
        self.assertEqual(self.request(self.menu_path(), headers={'Host': 'example.invalid'})[0], 403)
        self.assertIn('Git destinations', self.sections()[1])

    @unittest.skipUnless(sys.platform == 'darwin', 'native window on macOS')
    def test_reveal_requires_the_local_form_and_never_serves_terms(self):
        import threading
        from telonion.gui import Window as Server
        with Server(self.repo_dir, 0) as server:
            self.port = server.server_port
            self.origin = f'http://127.0.0.1:{self.port}'
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                path = server.page_path + '/reveal'
                page = self.request('/')[1]
                ticket = re.search(r'name="request" value="([a-f0-9]+)"', page)[1]
                with patch.object(server.viewer, 'open') as launch:
                    self.assertEqual(self.request(path)[0], 404)
                    self.assertEqual(self.request('/reveal', {'request': ticket})[0], 404)
                    self.assertEqual(self.request(path, {'request': 'wrong'})[0], 403)
                    wrong = ('1' if ticket[0] == '0' else '0') + ticket[1:]
                    self.assertEqual(self.request(path, {'request': wrong})[0], 403)
                    for headers in ({'Origin': 'null'}, {'Origin': 'http://example.invalid'},
                                    {'Host': 'other.invalid'}, {'Content-Type': 'text/plain'}):
                        self.assertEqual(self.request(path, {'request': ticket}, headers)[0], 403)
                    launch.assert_not_called()
                    self.assertEqual(self.request(path, {'request': ticket}), (204, ''))
                    launch.assert_called_once_with()
                    launch.side_effect = OSError('private viewer error')
                    status, error = self.request(path, {'request': ticket})
                    self.assertEqual(status, 503)
                    self.assertNotIn('private viewer error', error)
                self.assertNotIn('quokka', page)
                menu = json.dumps(self.menu())
                for hidden in ('quokka', 'reveal', ticket):
                    self.assertNotIn(hidden, menu.lower())
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def test_no_exceptions_or_current_approvals_has_an_explicit_empty_state(self):
        self.git(self.repo_dir, 'config', 'telonion.holdCredits', 'true')
        self.git(self.repo_dir, 'config', 'telonion.allowCode', '')
        self.git(self.repo_dir, 'remote', 'add', 'withdrawn', self.bare())
        for flags in ([], ['--remove']):
            self.assertEqual(self.command('destination', '-C', self.repo_dir, *flags, 'withdrawn').returncode, 0)
        self.launch()
        blocked, permitted = self.sections()
        self.assertIn('All prepared directories', blocked)
        self.assertIn('No configured exceptions or approvals.', permitted)

    def test_extension_installs_starts_and_removes_only_its_own_manifest(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.port = sock.getsockname()[1]
        self.origin = f'http://127.0.0.1:{self.port}'
        install = ('extension', 'install', '-C', self.repo_dir, '--port', str(self.port))
        for _ in range(2):
            self.assertEqual(self.command(*install).returncode, 0)
        path = self.state / 'extensions/telonion.json'
        manifest = json.loads(path.read_text())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual((manifest['extension'], manifest['id'], manifest['maker']), (1, 'telonion', 'Haedo Labs™'))
        self.assertEqual(manifest['menu'], self.origin + self.menu_path())
        self.assertEqual(manifest['open'] + '/menu', manifest['menu'])
        self.assertEqual(manifest['run']['verbs'], ['start'])
        run = subprocess.run([*manifest['run']['command'], 'start'], cwd=self.box,
                             capture_output=True, text=True, timeout=15)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        try:
            self.assertEqual(self.menu()['menu'], 1)
            self.assertEqual(self.request(urlsplit(manifest['open']).path)[0], 200)
            self.assertIn('Credentials', self.sections()[0])
            self.assertEqual(self.command('extension', 'remove').returncode, 0)
            self.assertFalse(path.exists())
            other = self.repo('other-repository')
            self.assertEqual(self.command('extension', 'install', '-C', other, '--port', str(self.port)).returncode, 0)
            replacement = json.loads(path.read_text())
            for key in ('menu', 'open'):
                self.assertEqual(self.request(urlsplit(replacement[key]).path)[0], 404)
            busy = self.command('extension', '-C', other, '--port', str(self.port), 'start')
            self.assertNotEqual(busy.returncode, 0)
            self.assertNotEqual(self.command('extension', 'stop', '-C', other, '--port', str(self.port)).returncode, 0)
            self.assertTrue(self.menu()['summary'])
            self.assertEqual(self.command('extension', 'remove').returncode, 0)
        finally:
            stopped = self.command('extension', 'stop', '-C', self.repo_dir, '--port', str(self.port))
            self.assertEqual(stopped.returncode, 0)
        path.write_text('{"id":"other"}')
        self.assertNotEqual(self.command(*install).returncode, 0)
        self.assertNotEqual(self.command('extension', 'remove').returncode, 0)
        self.assertEqual(path.read_text(), '{"id":"other"}')
