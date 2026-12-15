"""Regressions for the 0.5.2 reliability, correctness, and privacy fixes."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
import warnings
from unittest.mock import patch

from _helpers import BIN, Box
from telonion import fingerprint, hook, scan
from telonion.destinations import (approve_file, destination_states, destinations, endpoint, named_endpoint,
                                   set_destination)


class DestinationIdentity(Box):
    def setUp(self):
        super().setUp()
        self.words('sandpiper\n')
        self.repo_dir = self.repo()
        self.commit(self.repo_dir, {'notes': 'ready\n'})
        self.receiver = self.bare('receiver.git')

    def test_home_relative_and_alias_identities_match_git_and_each_other(self):
        self.git(self.repo_dir, 'remote', 'add', 'origin', '~/receiver.git')
        home = endpoint(self.repo_dir, '~/receiver.git')
        self.assertEqual(home, fingerprint(os.path.realpath(self.receiver)))
        self.assertEqual(named_endpoint(self.repo_dir, 'origin'), home)
        alias = Path(self.box, 'alias.git')
        alias.symlink_to(self.receiver, target_is_directory=True)
        self.assertEqual(endpoint(self.repo_dir, str(alias)), home)
        nested = Path(self.repo_dir, 'nested')
        nested.mkdir()
        relative = os.path.relpath(alias, self.repo_dir)
        self.assertEqual(endpoint(str(nested), relative), home)
        self.assertNotEqual(endpoint(self.repo_dir, 'example.invalid:~/receiver.git'), home)
        set_destination(self.repo_dir, 'origin', 'allow')
        self.assertEqual(destination_states(self.repo_dir), {'origin': 'allow'})

    def test_changing_the_effective_receiver_requires_new_approval(self):
        self.git(self.repo_dir, 'remote', 'add', 'origin', '~/receiver.git')
        set_destination(self.repo_dir, 'origin', 'release')
        other = self.bare('other.git')
        self.git(self.repo_dir, 'remote', 'set-url', '--push', 'origin', other)
        self.assertEqual(destination_states(self.repo_dir), {'origin': 'endpoint changed'})

    def test_unknown_home_relative_user_fails_closed(self):
        with patch.object(scan.os.path, 'expanduser', side_effect=lambda value: value):
            with self.assertRaises(scan.GitError):
                endpoint(self.repo_dir, '~missing-user/receiver.git')


class HookOwnership(Box):
    def setUp(self):
        super().setUp()
        self.words('sandpiper\n')
        self.repo_dir = self.repo()
        self.path = Path(hook.hook_path(self.repo_dir))

    def write(self, path, body, executable=True):
        path.write_text(body)
        path.chmod(0o755 if executable else 0o644)

    def test_a_marker_in_a_custom_comment_does_not_transfer_ownership(self):
        body = f'#!/bin/sh\n# {hook.MARK}\necho custom check\nexit 0\n'
        self.write(self.path, body)
        self.assertEqual(hook.state(self.repo_dir)['hook'], "another tool's")
        done, _ = hook.install(self.repo_dir)
        self.assertTrue(done)
        self.assertEqual(Path(str(self.path) + '.chained').read_text(), body)

    def test_dangling_hook_links_and_nonexecutable_duplicate_chains_are_ambiguous(self):
        self.path.symlink_to('missing-check')
        done, _ = hook.install(self.repo_dir)
        self.assertFalse(done)
        self.assertTrue(self.path.is_symlink())
        self.path.unlink()
        body = '#!/bin/sh\nexit 0\n'
        self.write(self.path, body)
        self.write(Path(str(self.path) + '.chained'), body, executable=False)
        done, _ = hook.install(self.repo_dir)
        self.assertFalse(done)
        self.assertEqual(self.path.read_text(), body)
        self.assertFalse(os.access(str(self.path) + '.chained', os.X_OK))

    def test_crlf_wrappers_are_not_reported_healthy(self):
        self.assertTrue(hook.install(self.repo_dir)[0])
        self.path.write_bytes(hook.hook_body().replace('\n', '\r\n').encode())
        self.assertNotEqual(hook.state(self.repo_dir)['hook'], 'in place')
        result = subprocess.run([sys.executable, BIN, 'status', '--strict', self.repo_dir],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)

    def test_included_template_is_used_and_unset_at_its_actual_origin(self):
        template = Path(hook.own_template())
        hooks = template / 'hooks'
        hooks.mkdir(parents=True)
        self.write(hooks / 'pre-push', hook.hook_body())
        included = Path(self.box, 'included-gitconfig')
        included.write_text(f'[init]\n\ttemplateDir = {template}\n')
        self.git(self.box, 'config', '--global', 'include.path', str(included))
        self.assertEqual(hook.template_state()['dir'], str(template))
        done, words = hook.template_off()
        self.assertTrue(done, words)
        self.assertFalse((hooks / 'pre-push').exists())
        self.assertIsNone(hook.template_state()['dir'])

    def test_template_configuration_read_failure_is_not_an_unset_value(self):
        original = subprocess.run

        def failed(args, **kwargs):
            if 'config' in args and 'init.templateDir' in args:
                return subprocess.CompletedProcess(args, 2, '', '')
            return original(args, **kwargs)

        with patch.object(hook.subprocess, 'run', side_effect=failed):
            with self.assertRaises(scan.GitError):
                hook.template_state()


class PatternContainment(Box):
    def setUp(self):
        super().setUp()
        self.repo_dir = self.repo()

    def test_compiler_warnings_and_oversized_repetitions_never_expose_patterns(self):
        private = '[alpha&&beta]'
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            Path(self.words_file).write_text(private + '\n' + 'x{999999999999999999999999}\n')
            words = scan.Words.read(self.words_file)
        self.assertEqual(caught, [])
        self.assertTrue(words.spans(private))
        self.assertTrue(words.spans('x{999999999999999999999999}'))
        self.assertNotIn('alpha', ''.join(str(item.message) for item in caught))

    def test_oversized_pattern_preserves_directory_json_contract(self):
        Path(self.words_file).write_text('x{999999999999999999999999}\n')
        stage = Path(self.box, 'stage')
        stage.mkdir()
        (stage / 'page').write_text('ordinary\n')
        target = 'cloudflare-pages/' + 'a' * 32 + '/example/production/main'
        result = subprocess.run([sys.executable, BIN, 'check', '-C', self.repo_dir, '--directory', str(stage),
                                 '--destination', target, '--json'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['reasons'], ['destination_unapproved'])


class HistoryCompleteness(Box):
    def setUp(self):
        super().setUp()
        self.words('sandpiper\n')
        self.repo_dir = self.repo()
        self.first = self.commit(self.repo_dir, {'notes': 'first\n'})

    def test_unborn_and_unreadable_head_are_distinguished(self):
        unborn = self.repo('unborn')
        self.stage(unborn, {'new': 'ready\n'})
        self.assertEqual(scan.read_commit(unborn, scan.read_words(unborn))['files'], 1)
        oid = self.head(self.repo_dir)
        object_path = Path(self.repo_dir, '.git/objects', oid[:2], oid[2:])
        object_path.unlink()
        self.stage(self.repo_dir, {'next': 'next\n'})
        with self.assertRaises(scan.GitError):
            scan.read_commit(self.repo_dir, scan.read_words(self.repo_dir))

    def test_shallow_full_history_is_incomplete_but_a_sufficient_increment_is_valid(self):
        self.commit(self.repo_dir, {'second': 'second\n'})
        self.commit(self.repo_dir, {'third': 'third\n'})
        clone = Path(self.box, 'clone')
        subprocess.run(['git', 'clone', '-q', '--depth', '2', 'file://' + self.repo_dir, str(clone)], check=True)
        parent = self.head(str(clone), 'HEAD^')
        with self.assertRaises(scan.GitError):
            scan.read_push(str(clone), ['HEAD'], [], scan.read_words(str(clone)))
        result = scan.read_push(str(clone), ['HEAD'], [parent], scan.read_words(str(clone)))
        self.assertEqual(result['commits'], 1)


class ExplicitSelection(Box):
    def setUp(self):
        super().setUp()
        self.words('sandpiper\n')
        self.caller = self.repo('caller')
        self.commit(self.caller, {'notes': 'caller\n'})

    def test_invalid_explicit_repository_never_uses_the_caller(self):
        regular = Path(self.box, 'regular')
        regular.write_text('not a repository\n')
        for selection in ('', str(Path(self.box, 'missing')), str(regular)):
            for args in (('check', '--staged'), ('install',), ('destination', 'origin')):
                with self.subTest(selection=selection, args=args):
                    result = subprocess.run([sys.executable, BIN, *args, '-C', selection], cwd=self.caller,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 2)
                    self.assertNotIn('telonion.', self.git(self.caller, 'config', '--local', '--list'))


class ReleaseReadiness(Box):
    def setUp(self):
        super().setUp()
        self.words('sandpiper\n')
        self.first = self.repo('first')
        self.second = self.repo('second')
        for repo in (self.first, self.second):
            self.commit(repo, {'notes': 'ready\n'})
            self.git(repo, 'remote', 'add', 'origin', self.bare(Path(repo).name + '.git'))
            self.assertTrue(hook.install(repo)[0])
            set_destination(repo, 'origin', 'release')

    def command(self, *args):
        return subprocess.run([sys.executable, BIN, *args], cwd=self.box, capture_output=True, text=True)

    def test_typed_policy_is_validated_and_other_repositories_still_report(self):
        self.git(self.second, 'config', 'telonion.holdCredits', 'not-a-boolean')
        result = self.command('status', '--release', 'origin', self.first, self.second)
        self.assertEqual(result.returncode, 2)
        self.assertIn('first', result.stdout)
        self.assertIn('repository 2', result.stdout)
        self.git(self.second, 'config', '--unset', 'telonion.holdCredits')
        self.git(self.second, 'config', 'telonion.allowRewrite', 'not-a-boolean')
        self.assertEqual(self.command('status', '--release', 'origin', self.second).returncode, 2)

    def test_release_health_is_scoped_and_environment_paths_match_the_hook(self):
        self.git(self.first, 'remote', 'add', 'other', self.bare('other.git'))
        set_destination(self.first, 'other', 'allow')
        self.git(self.first, 'remote', 'set-url', '--push', 'other', self.bare('changed.git'))
        del os.environ['TELONION_WORDS']
        os.environ['TELONION_WORDS'] = 'policy.txt'
        Path(self.first, 'policy.txt').write_text('sandpiper\n')
        result = self.command('status', '--release', 'origin', self.first)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_each_selected_repository_gets_a_main_word_list_summary(self):
        result = self.command('status', self.first, self.second)
        self.assertGreaterEqual(result.stdout.count('word list:'), 2)


class ChangedInventory(Box):
    def setUp(self):
        super().setUp()
        self.words('quokka\n')
        self.repo_dir = self.repo()

    def test_opaque_blob_and_patch_readers_do_not_duplicate_findings(self):
        self.commit(self.repo_dir, {'picture.png': 'quokka in readable bytes\n'})
        result = scan.read_push(self.repo_dir, ['HEAD'], [], scan.read_words(self.repo_dir))
        self.assertEqual(len(result['private']), 1)
        self.assertEqual(len(result['opaque']), 1)

    def test_submodule_ignore_settings_do_not_hide_names_or_pointers(self):
        base = self.commit(self.repo_dir, {'notes': 'ready\n'})
        self.git(self.repo_dir, 'update-index', '--add', '--cacheinfo', '160000,' + base + ',quokka-module')
        self.git(self.repo_dir, 'commit', '-qm', 'pointer')
        self.git(self.repo_dir, 'config', 'diff.ignoreSubmodules', 'all')
        result = scan.read_push(self.repo_dir, ['HEAD'], [base], scan.read_words(self.repo_dir))
        self.assertTrue(any(where.endswith(' new file') and text == '[private]-module'
                            for where, text in result['private']))
        self.assertEqual([kind for _, _, _, kind in result['opaque']], ['submodule'])


class AdditionalCorrections(Box):
    def setUp(self):
        super().setUp()
        self.words('sandpiper\n')
        self.repo_dir = self.repo()
        self.receiver = self.bare()
        self.git(self.repo_dir, 'remote', 'add', 'origin', self.receiver)
        self.commit(self.repo_dir, {'asset.pdf': 'first\n'})

    def test_complete_references_with_closing_punctuation_are_not_literals(self):
        for text in ('password=${EXAMPLE_PASSWORD})', 'password=[${EXAMPLE_PASSWORD}]',
                     'token="$EXAMPLE_TOKEN_2"),'):
            with self.subTest(text=text):
                self.assertIsNone(scan.credential_spans(text)[0])

    def test_destination_replacement_accepts_existing_whitespace(self):
        set_destination(self.repo_dir, 'origin', 'allow')
        key = destinations(self.repo_dir)['origin'][1]
        self.git(self.repo_dir, 'config', '--local', '--replace-all', 'telonion.destination',
                 'origin   allow   ' + key)
        set_destination(self.repo_dir, 'origin', 'release')
        self.assertEqual(destinations(self.repo_dir), {'origin': ('release', key)})

    def test_file_withdrawal_remains_available_after_destination_removal(self):
        set_destination(self.repo_dir, 'origin', 'release')
        approve_file(self.repo_dir, 'origin', 'asset.pdf', 'HEAD')
        set_destination(self.repo_dir, 'origin', 'removed')
        approve_file(self.repo_dir, 'origin', 'asset.pdf', 'HEAD', remove=True)
        self.assertNotIn('approvedfile', self.git(self.repo_dir, 'config', '--local', '--list').lower())

    def test_stage_inside_receipt_store_is_refused(self):
        stage = Path(self.repo_dir, '.git/info/telonion-receipts/stage')
        stage.mkdir(parents=True)
        (stage / 'page').write_text('ready\n')
        target = 'cloudflare-pages/' + 'a' * 32 + '/example/production/main'
        result = subprocess.run([sys.executable, BIN, 'check', '-C', self.repo_dir, '--directory', str(stage),
                                 '--destination', target, '--receipt', '--json'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['reasons'], ['receipt_unavailable'])
        self.assertEqual(list(stage.parent.glob('*.json')), [])


if __name__ == '__main__':
    unittest.main()
