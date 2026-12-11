"""Repository selection and transport settings at the command boundary."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

from _helpers import BIN, Box
from telonion import cli


class Selection(Box):
    def setUp(self):
        super().setUp()
        self.words('sandpiper\n')
        self.main = Path(self.repo('project'))
        self.commit(self.main, {'notes.txt': 'first\n'})
        self.linked = Path(self.box, 'edition')
        self.git(self.main, 'worktree', 'add', '-qb', 'edition', self.linked)
        self.caller = Path(self.repo('caller'))
        self.commit(self.caller, {'notes.txt': 'other notes\n'})
        self.inherited = dict(os.environ, GIT_DIR=str(self.caller / '.git'), GIT_WORK_TREE=str(self.caller),
                              GIT_COMMON_DIR=str(self.caller / '.git'), GIT_INDEX_FILE=str(self.caller / '.git/index'),
                              GIT_OBJECT_DIRECTORY=str(self.caller / '.git/objects'))

    def command(self, *args, env=None, cwd=None):
        return subprocess.run([sys.executable, BIN, *args], cwd=cwd or self.box, env=env, text=True,
                              capture_output=True, timeout=20)

    def test_selection_clears_every_variable_git_identifies_as_repository_local(self):
        names = self.git(self.main, 'rev-parse', '--local-env-vars').splitlines()
        with patch.dict(os.environ, dict.fromkeys(names, 'example')):
            selected = cli._command_environment(SimpleNamespace(command='status', repos=[self.linked]))
        self.assertFalse(set(names).intersection(selected))

    def test_explicit_checkout_uses_its_index_but_a_hook_keeps_gits_temporary_index(self):
        self.stage(self.linked, {'draft.txt': 'sandpiper\n'})
        temporary = dict(os.environ, GIT_INDEX_FILE=str(Path(self.box, 'commit-index')))
        subprocess.run(['git', '-C', self.linked, 'read-tree', 'HEAD'], env=temporary, check=True)
        for env in (temporary, self.inherited):
            with self.subTest(index=env['GIT_INDEX_FILE']):
                result = self.command('check', '--staged', '-C.', cwd=self.linked, env=env)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('draft.txt:1: [private]', result.stdout)
        for args in (('check', '--staged'), ('hook', '--as', 'pre-commit')):
            result = self.command(*args, cwd=self.linked, env=temporary)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('0 added lines', result.stdout + result.stderr)

    def test_embedded_estimate_preserves_global_policy_and_leaves_the_caller_environment_intact(self):
        self.commit(self.linked, {'edition.txt': 'sandpiper\n'})
        self.git(self.main, 'config', '--global', 'telonion.words', self.words_file)
        other_list = self.caller / 'words.txt'
        other_list.write_text('petrel\n')
        env = dict(self.inherited, GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='telonion.words',
                   GIT_CONFIG_VALUE_0=str(other_list), GIT_ALLOW_PROTOCOL='file')
        del env['TELONION_WORDS']
        script = ('import os, sys\n'
                  'from telonion.cli import main\n'
                  'before = os.environ.copy()\n'
                  'code = main(["check", "--all", "-C", sys.argv[1]])\n'
                  'assert before == os.environ, "caller environment changed"\n'
                  'sys.exit(code)\n')
        result = subprocess.run([sys.executable, '-c', script, self.linked], cwd=Path(BIN).parents[1], env=env,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.stderr, '')
        self.assertEqual(result.returncode, 1)
        self.assertIn('edition.txt:1: [private]', result.stdout)

    def test_approvals_and_preview_receipt_belong_to_the_linked_checkout(self):
        origin = self.bare('edition.git')
        self.git(self.main, 'remote', 'add', 'origin', origin)
        self.git(self.caller, 'remote', 'add', 'origin', self.bare('other.git'))
        self.commit(self.linked, {'guide.pdf': 'plain edition\n'})
        for args in (('destination', '--release', 'origin'), ('approve', 'origin', 'guide.pdf'),
                     ('check', '--live', '--receipt', 'edition')):
            result = self.command(*args, '-C', self.linked, env=self.inherited)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        receipt, = (self.main / '.git/info/telonion-receipts').glob('*.json')
        record = json.loads(receipt.read_text())
        self.assertEqual((record['source'], record['decision'], record['policy']), ('preview', 'passed', 'release'))
        self.assertEqual((record['commits'], record['name_only'], record['approved_files']), (2, 1, 1))
        self.assertFalse((self.caller / '.git/info/telonion-receipts').exists())
        self.assertNotIn('telonion.', self.git(self.caller, 'config', '--local', '--list'))
        self.assertEqual(self.git(origin, 'for-each-ref'), '')

    def test_embedded_directory_check_writes_its_receipt_to_the_callers_stream(self):
        stage = Path(self.box, 'stage')
        stage.mkdir()
        (stage / 'page').write_text('Edition one.\n')
        target = 'cloudflare-pages/' + 'ab' * 16 + '/edition/preview/main'
        self.assertEqual(self.command('destination', '-C', self.linked, '--publish', target).returncode, 0)
        out, errors = StringIO(), StringIO()
        with patch.dict(os.environ, self.inherited), redirect_stdout(out), redirect_stderr(errors):
            code = cli.main(['check', '-C', str(self.linked), '--directory', str(stage), '--destination', target,
                             '--receipt', '--json'])
            self.assertEqual(code, 0)
            self.assertEqual(errors.getvalue(), '')
            self.assertEqual(cli.main(['destination', '-C', str(self.linked), '--publish', 'invalid']), 2)
        saved, = (self.main / '.git/info/telonion-receipts').glob('*.json')
        self.assertEqual(json.loads(out.getvalue()), json.loads(saved.read_text()))
        self.assertIn('Telonion: use cloudflare-pages/', errors.getvalue())
        self.assertFalse((self.caller / '.git/info/telonion-receipts').exists())

    def test_install_words_and_status_use_the_selected_repository(self):
        for args in (('words', '--here', '--init'), ('install', '--update')):
            result = self.command(*args, '-C', self.linked, env=self.inherited)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for relative in ('info/telonion-words', 'hooks/pre-push'):
            self.assertTrue((self.main / '.git' / relative).is_file())
            self.assertFalse((self.caller / '.git' / relative).exists())
        self.git(self.main, 'config', 'telonion.checkCommits', 'false')
        self.assertEqual(self.command('status', '--strict', self.linked, env=self.inherited).returncode, 0)
        self.assertEqual(self.command('status', '--strict', self.linked, self.caller, env=self.inherited).returncode, 1)
        result = self.command('uninstall', '-C', self.linked, env=self.inherited)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.main / '.git/hooks/pre-push').exists())

    def test_only_offline_history_estimates_disable_git_transports(self):
        self.git(self.main, 'remote', 'add', 'origin', self.bare())
        tools = Path(self.box, 'tools')
        tools.mkdir()
        log = Path(self.box, 'git-flags')
        shim = tools / 'git'
        shim.write_text('#!/bin/sh\n'
                        'printf "%s:%s\\n" "${GIT_NO_LAZY_FETCH-unset}" "${GIT_ALLOW_PROTOCOL-unset}" '
                        f'>> {shlex.quote(str(log))}\nexec {shlex.quote(shutil.which("git"))} "$@"\n')
        shim.chmod(0o755)
        env = dict(os.environ, PATH=str(tools) + os.pathsep + os.environ['PATH'], GIT_ALLOW_PROTOCOL='file',
                   GIT_NO_LAZY_FETCH='0')
        for args, expected in ((('check',), '1:'), (('check', '--all', '-C', self.linked), '1:'),
                               (('check', '--staged'), '0:file'), (('hook', '--as', 'pre-commit'), '0:file'),
                               (('check', '--live', '-C', self.linked, 'edition'), '0:file')):
            with self.subTest(command=args):
                log.write_text('')
                result = self.command(*args, cwd=self.linked, env=env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(set(log.read_text().splitlines()), {expected})
