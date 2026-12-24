"""A read-only view of the selected repository’s configured rules and approvals."""
from contextlib import ExitStack
import errno
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
from string import Template
import sys
import threading
import webbrowser

from . import short_path
from .extension import STOP_HEADER, WINDOW_HEADER, origin, window_identity, window_path
from .policy import PolicyRepository, read_policy
from .reveal import NativeViewer
from .scan import GitError


UI = Path(__file__).parent / 'ui'
ROOT = UI.parent.parent
ASSETS = {
    '/style.css': (UI / 'style.css', 'text/css; charset=utf-8'),
    '/mark.png': (ROOT / 'brand/logo-32.png', 'image/png'),
    '/name.svg': (ROOT / 'docs/name-dark.svg', 'image/svg+xml'),
    '/regular.woff2': (UI / 'libre-franklin-400.woff2', 'font/woff2'),
    '/medium.woff2': (UI / 'libre-franklin-500.woff2', 'font/woff2'),
}


def _section(title, rules, clean):
    items = ''.join(f'<li>{html.escape(clean(rule))}</li>' for rule in rules)
    return f'<section id="{title.lower()}"><h2>{title}</h2><ul>{items}</ul></section>'


class Window(ThreadingHTTPServer):
    daemon_threads = False  # let the local stop request finish before the process exits

    def __init__(self, repo, port):
        self._folders = ExitStack()
        with self._folders as folders:
            self.policy_repo, _ = PolicyRepository.locate(repo, folders)
            self.repo = self.policy_repo.root
            self.page_path = window_path(self.repo)
            self.identity = window_identity(self.policy_repo)
            self.viewer = NativeViewer(self.policy_repo) if sys.platform == 'darwin' else None
            self.form_token = secrets.token_hex(32)
            self.template = Template((UI / 'page.html').read_text(encoding='utf-8'))
            super().__init__(('127.0.0.1', port), Handler)
            self.host = f'127.0.0.1:{self.server_port}'
            self.url = origin(self.server_port) + '/'
            self._folders = folders.pop_all()

    def page(self):
        reveal = ''
        try:
            words, clean, blocked, permitted = read_policy(self.policy_repo)
            repo = short_path(self.repo, clean)
            sections = _section('Blocked', blocked, clean) + _section('Permitted', permitted, clean)
            if self.viewer and words and (words.words or words.allows):
                reveal = (f'<form method="post" action="{self.page_path}/reveal">'
                          f'<button type="submit" name="request" value="{self.form_token}">Reveal terms</button>'
                          '<span>Use Touch ID or your Mac password.</span></form>')
        except (GitError, OSError, UnicodeError):
            repo = 'Selected repository'
            sections = '<p role="status">Policy unavailable. The repository settings or word lists could not be read.</p>'
        return self.template.substitute(repo=html.escape(repo), sections=sections, reveal=reveal)

    def menu(self):
        return dict(menu=1, summary='Repository policy', alerts=[],
                    lines=[dict(title=name, action=dict(open=self.page_path + '#' + name.lower()))
                           for name in ('Blocked', 'Permitted')])

    def handle_error(self, request, client_address):
        # Local paths and request data do not belong in a server log.
        pass

    def server_close(self):
        try:
            super().server_close()
            if self.viewer:
                self.viewer.close()
        finally:
            self._folders.close()


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, format, *args):
        pass

    def reply(self, status, body=b'', mime='text/plain; charset=utf-8', headers=()):
        if isinstance(body, str):
            body = body.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', mime)
        if status != 204:
            self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'none'; img-src 'self'; style-src 'self'; "
                         "font-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        hosts = self.headers.get_all('Host')
        if hosts == [self.server.host] or (self.server.server_port == 80 and hosts == ['127.0.0.1']):
            return True
        self.reply(403, 'Use the local GUI address.')
        return False

    def do_GET(self):
        if not self.local():
            return
        if self.path in ('/', self.server.page_path):
            self.reply(200, self.server.page(), 'text/html; charset=utf-8')
        elif self.path == self.server.page_path + '/menu':
            self.reply(200, json.dumps(self.server.menu()), 'application/json',
                       [(WINDOW_HEADER, self.server.identity)])
        elif self.path in ASSETS:
            path, mime = ASSETS[self.path]
            self.reply(200, path.read_bytes(), mime)
        else:
            self.reply(404, 'Page not found.')

    def do_POST(self):
        if not self.local():
            return
        if self.server.viewer and self.path == self.server.page_path + '/reveal':
            return self.reveal()
        if self.path != self.server.page_path + '/stop':
            return self.reply(404, 'Page not found.')
        if self.headers.get('Origin') is not None or self.headers.get_all(STOP_HEADER) != ['stop']:
            return self.reply(403, 'Stop the GUI from the local command.')
        self.server.shutdown()
        self.reply(204)

    def reveal(self):
        expected = ('request=' + self.server.form_token).encode('ascii')
        if (self.headers.get_all('Origin') != [origin(self.server.server_port)]
                or self.headers.get_content_type() != 'application/x-www-form-urlencoded'
                or self.headers.get('Transfer-Encoding') is not None
                or self.headers.get_all('Content-Length') != [str(len(expected))]
                or not secrets.compare_digest(self.rfile.read(len(expected)), expected)):
            return self.reply(403, 'Use Reveal terms on the local policy page.')
        try:
            self.server.viewer.open()
        except (GitError, OSError):
            return self.reply(503, 'The native viewer could not start. It needs macOS and Apple’s Command Line Tools.')
        self.reply(204)


def serve(repo, port, open_browser):
    if not 0 <= port <= 65535:
        raise GitError('use a GUI port from 0 to 65535')
    try:
        server = Window(repo, port)
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            raise GitError('the GUI port is in use; stop the running service or select another port with --port') from None
        raise GitError('the local GUI could not start; check the port and installation') from None
    with server:
        print(f'Telonion GUI: {server.url}', flush=True)
        if open_browser:
            threading.Thread(target=webbrowser.open_new_tab, args=(server.url,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
