"""Release decisions against fictional policy, local Git objects, and a local bare destination."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from _helpers import BIN, TOKEN, Box
from telonion import hook, scan


class ReleasePolicy(Box):
    def setUp(self):
        super().setUp()
        self.r = self.repo()
        self.words('sandpiper\n')
        self.git(self.r, 'remote', 'add', 'origin', self.bare())
        self.commit(self.r, {'notes': 'ready\n'})

    def command(self, *args):
        return subprocess.run([sys.executable, BIN, *args], cwd=self.r, capture_output=True, text=True)

    def test_exception_covers_a_complete_match_on_the_original_text(self):
        self.words('shore bird\nbird\nallow: shore\nallow: bird house\n')
        words = scan.read_words(self.r)
        self.assertEqual(words.spans('shore bird house'), [(0, 10)])
        self.assertEqual(words.spans('bird house'), [])
        self.assertEqual(scan.cleaner(words)('shore bird house'), '[private] house')

    def test_invalid_lists_stop_checks_and_utf8_bom_is_supported(self):
        words = Path(self.words_file)
        words.write_bytes(b'\xef\xbb\xbfsandpiper\n')
        self.assertTrue(scan.read_words(self.r).spans('sandpiper'))
        for body in (b'sand\xffpiper\n', b's\x00a\x00n\x00d'):
            words.write_bytes(body)
            self.assertEqual(self.command('check', '--staged').returncode, 2)
        words.write_text('include: test-list\n')
        (words.parent / 'test-list').write_bytes(b'\xff')
        p = self.command('check', '--all')
        self.assertEqual(p.returncode, 2)
        self.assertIn('main word list line 1', p.stdout + p.stderr)
        self.assertNotIn('test-list', p.stdout + p.stderr)

    def test_failed_common_directory_lookup_is_an_incomplete_git_read(self):
        original = subprocess.run

        def run(args, **options):
            if '--git-common-dir' in args:
                return subprocess.CompletedProcess(args, 1, b'', b'')
            return original(args, **options)

        with patch.object(subprocess, 'run', run):
            with self.assertRaises((scan.ListError, scan.GitError)):
                scan.read_words(self.r)

    def test_required_policy_sources_apply_to_git_and_directory(self):
        self.git(self.r, 'config', '--add', 'telonion.requiredWordList', 'main')
        self.git(self.r, 'config', '--add', 'telonion.requiredWordList', 'repository')
        root = Path(self.box, 'stage')
        root.mkdir()
        target = 'cloudflare-pages/' + 'a' * 32 + '/example/production/main'
        self.assertEqual(self.command('destination', '--publish', target).returncode, 0)
        directory = ('check', '--directory', str(root), '--destination', target, '--json')
        p = self.command(*directory)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(json.loads(p.stdout)['reasons'], ['policy_unavailable'])
        self.assertEqual(self.command('check', '--staged').returncode, 2)
        Path(self.r, '.git/info/telonion-words').write_text('allow: bird house\n')
        self.assertEqual(self.command(*directory).returncode, 0)
        self.assertEqual(self.command('check', '--staged').returncode, 0)
        self.git(self.r, 'config', '--add', 'telonion.requiredWordList', os.fsdecode(b'\xff'))
        p = self.command(*directory)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(json.loads(p.stdout)['reasons'], ['policy_unavailable'])

    def test_release_needs_a_blocking_pattern_and_a_named_health_check(self):
        self.assertTrue(hook.install(self.r)[0])
        self.assertNotEqual(self.command('status', '--strict', '--release', 'origin').returncode, 0)
        self.assertEqual(self.command('destination', '--release', 'origin').returncode, 0)
        self.assertEqual(self.command('status', '--strict', '--release', 'origin').returncode, 0)
        self.words('# empty\n')
        self.assertNotEqual(self.command('status', '--strict', '--release', 'origin').returncode, 0)
        self.assertNotEqual(self.command('status', '--strict').returncode, 0)
        result = self.command('check', '--live', '--remote', 'origin', '--receipt', 'main')
        self.assertNotEqual(result.returncode, 0)
        receipt, = Path(self.r, '.git/info/telonion-receipts').glob('*.json')
        self.assertEqual(json.loads(receipt.read_text())['decision'], 'incomplete')

    def test_readable_blob_findings_survive_file_approval(self):
        asset = Path(self.r, 'picture.png')
        asset.write_bytes(b'public\0sandpiper\n' + TOKEN.encode() + b'\xff')
        self.git(self.r, 'add', asset.name)
        staged = self.command('check', '--staged')
        self.assertEqual(staged.returncode, 1)
        self.git(self.r, 'commit', '-qm', 'picture')
        self.assertTrue(hook.install(self.r)[0])
        self.assertEqual(self.command('destination', '--release', 'origin').returncode, 0)
        self.assertEqual(self.command('approve', 'origin', asset.name).returncode, 0)
        for result in (staged, self.command('check', '--all'), self.command('check', '--live', 'main'),
                       subprocess.run(['git', 'push', 'origin', 'main'], cwd=self.r, capture_output=True, text=True)):
            output = result.stdout + result.stderr
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('picture.png:1', output)
            self.assertIn('picture.png:2', output)
            self.assertNotIn(TOKEN, output)
            self.assertNotIn('sandpiper', output)
        self.assertEqual(self.git(self.r, 'ls-remote', 'origin'), '')

    def test_identities_receive_the_credential_check(self):
        self.git(self.r, 'config', 'user.name', TOKEN)
        self.commit(self.r, {'other': 'ordinary\n'})
        for flags in (('--all',), ('--staged',)):
            p = self.command('check', *flags)
            self.assertEqual(p.returncode, 1)
            self.assertIn('author', p.stdout)
            self.assertNotIn(TOKEN, p.stdout + p.stderr)

    def test_binary_classification_uses_all_bytes_of_a_blob(self):
        path = Path(self.r, 'table')
        path.write_bytes(b'ordinary line\n' * 10000 + b'\xff')
        self.commit(self.r, {})
        self.assertEqual(self.command('destination', '--release', 'origin').returncode, 0)
        p = self.command('check', '--live', 'main')
        self.assertEqual(p.returncode, 1)
        self.assertIn('no approval for release', p.stdout)
        self.assertEqual(self.command('approve', 'origin', path.name).returncode, 0)
        self.assertEqual(self.command('check', '--live', 'main').returncode, 0)

    def test_release_cannot_use_a_partial_file_approval_policy(self):
        self.assertTrue(hook.install(self.r)[0])
        self.assertEqual(self.command('destination', '--release', 'origin').returncode, 0)
        self.assertEqual(self.command('status', '--release', 'origin').returncode, 0)
        self.git(self.r, 'config', '--add', 'telonion.approvedFile', 'invalid-record')
        self.assertNotEqual(self.command('check', '--live', 'main').returncode, 0)
        self.assertNotEqual(self.command('status', '--release', 'origin').returncode, 0)

    def test_embedded_tag_is_read_with_the_merge_commit(self):
        oid = self.head(self.r)
        record = (b'mergetag object ' + oid.encode() + b'\n type commit\n tag travel\n'
                  b' tagger Reader <r@example.org>\n \n sandpiper\n Assisted-by: Example\n\nNotes\n')
        with patch.object(scan, '_batch_objects', return_value=[(oid, record)]):
            from telonion import credits
            r = scan.read_push(self.r, [oid], words=scan.read_words(self.r), credit_check=credits.in_message)
        self.assertTrue(any('embedded tag' in where for where, _ in r['private']))
        self.assertTrue(r['credits'])

    def test_enrolled_chains_are_required_after_reinstallation(self):
        for name in hook.HOOKS:
            path = Path(hook.hook_path(self.r, name))
            path.write_text('#!/bin/sh\nexit 0\n')
            path.chmod(0o755)
        self.assertTrue(hook.install(self.r)[0])
        message = Path(self.box, 'draft')
        message.write_text('ready\n')
        for name in hook.HOOKS:
            chain = Path(hook.hook_path(self.r, name) + '.chained')
            chain.chmod(0o644)
            self.assertEqual(self.command('status', '--strict').returncode, 1)
            args = (('check', '--live', 'main') if name == 'pre-push' else
                    ('hook', '--as', name, '--first', str(chain), '--', str(message)))
            result = self.command(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('required chained hook', result.stdout + result.stderr)
            chain.chmod(0o755)
        chain = Path(hook.hook_path(self.r) + '.chained')
        chain.unlink()
        self.assertFalse(hook.install(self.r, update=True)[0])
        self.assertNotEqual(self.command('check', '--live', 'main').returncode, 0)

    def test_failed_wrapper_write_preserves_the_original_guard(self):
        path = Path(hook.hook_path(self.r))
        content = '#!/bin/sh\nexit 1\n'
        path.write_text(content)
        path.chmod(0o755)
        with patch.object(hook, '_write_hook', side_effect=OSError('write failed')), self.assertRaises(OSError):
            hook.install(self.r)
        self.assertEqual(path.read_text(), content)
        self.assertTrue(os.access(path, os.X_OK))
        self.assertTrue(hook.install(self.r)[0])
        self.assertEqual(Path(str(path) + '.chained').read_text(), content)

    def test_release_readiness_and_general_strict_health_are_independent(self):
        self.assertTrue(hook.install(self.r, update=True)[0])
        self.assertEqual(self.command('destination', '--release', 'origin').returncode, 0)
        self.assertEqual(self.command('status', '--release', 'origin').returncode, 0)
        self.assertEqual(self.command('status', '--strict', '--release', 'origin').returncode, 1)

    def test_release_readiness_accounts_for_a_separate_uploader(self):
        self.assertEqual(self.command('destination', '--release', 'origin').returncode, 0)
        self.git(self.r, 'config', 'telonion.transferHook', 'true')
        self.assertTrue(hook.install(self.r)[0])
        self.assertEqual(self.command('status', '--release', 'origin').returncode, 0)
        chain = Path(hook.hook_path(self.r) + '.chained')
        chain.write_text('#!/bin/sh\nexit 0\n')
        chain.chmod(0o700)
        self.assertTrue(hook.install(self.r, update=True)[0])
        for flags in ((), ('--strict',)):
            result = self.command('status', *flags, '--release', 'origin')
            self.assertEqual(result.returncode, 1)
            self.assertIn('separate upload hook', result.stdout)
        self.assertEqual(self.command('status').returncode, 0)

    def test_updating_the_wrapper_preserves_the_selected_release(self):
        self.assertTrue(hook.install(self.r, update=True, pin=True)[0])
        with patch.object(hook.runtime, 'pin', side_effect=AssertionError('implicit upgrade')):
            self.assertTrue(hook.install(self.r, update=True)[0])
        self.assertEqual(self.command('destination', '--release', 'origin').returncode, 0)
        self.assertEqual(self.command('check', '--live', 'main').returncode, 0)
        self.git(self.r, 'push', 'origin', 'main')
        self.assertEqual(self.git(self.r, 'ls-remote', 'origin', 'refs/heads/main').split()[0], self.head(self.r))

    def test_pinned_hooks_use_a_verified_copy_outside_the_source(self):
        self.assertEqual(self.command('install', '--pin').returncode, 0)
        wrapper = Path(hook.hook_path(self.r)).read_text()
        self.assertNotIn(str(BIN), wrapper)
        self.assertEqual(self.command('status', '--strict').returncode, 0)
        self.assertEqual(self.command('check', '--live', 'main').returncode, 0)
        self.assertEqual(self.command('install', '--update').returncode, 0)
        self.assertEqual(Path(hook.hook_path(self.r)).read_text(), wrapper)
        hook_file = Path(hook.hook_path(self.r))
        hook_file.chmod(0o644)
        self.assertNotEqual(self.command('check', '--live', 'main').returncode, 0)
        hook_file.chmod(0o755)
        launchers = list(Path(self.box, '.local/share/telonion/releases').glob('*/bin/telonion'))
        self.assertEqual(len(launchers), 1)
        original = launchers[0].read_bytes()
        launchers[0].chmod(0o700)
        launchers[0].write_bytes(b'')
        result = subprocess.run(['git', 'push', 'origin', 'main'], cwd=self.r, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('pinned', result.stderr)
        self.assertEqual(self.git(self.r, 'ls-remote', 'origin'), '')
        launchers[0].write_bytes(original)
        module = launchers[0].parents[1] / 'telonion/scan.py'
        module.chmod(0o600)
        module.write_text('')
        self.assertNotEqual(self.command('status', '--strict').returncode, 0)
        self.assertNotEqual(self.command('check', '--live', '--receipt', 'main').returncode, 0)
        receipt, = Path(self.r, '.git/info/telonion-receipts').glob('*.json')
        self.assertEqual(json.loads(receipt.read_text())['decision'], 'incomplete')
