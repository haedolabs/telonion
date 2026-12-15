"""Version 1 structured inspection results and policy linting."""
import json
import os
from pathlib import Path
import subprocess
import sys

from _helpers import BIN, Box
from telonion import hook
from telonion.destinations import set_destination


class StructuredCommands(Box):
    def setUp(self):
        super().setUp()
        self.words('quokka[\ninclude: extra-list\n')
        Path(self.box, 'extra-list').write_text('allow: quokka-free\n')
        self.repo_dir = self.repo()
        self.receiver = self.bare()
        self.git(self.repo_dir, 'remote', 'add', 'origin', self.receiver)
        self.commit(self.repo_dir, {'notes': 'ready\n'})

    def command(self, *args):
        result = subprocess.run([sys.executable, BIN, *args], cwd=self.box, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.stderr, '', result.stdout + result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1, result.stdout)
        return result, json.loads(result.stdout)

    def assert_private(self, result, *values):
        self.assertNotIn('quokka', result.stdout)
        self.assertNotIn(self.repo_dir, result.stdout)
        self.assertNotIn(self.receiver, result.stdout)
        self.assertNotIn('extra-list', result.stdout)
        for value in values:
            self.assertNotIn(value, result.stdout)

    def test_staged_json_has_versioned_counts_decisions_and_reason_codes(self):
        self.stage(self.repo_dir, {'draft': 'quokka[ in text\n'})
        result, record = self.command('check', '--staged', '-C', self.repo_dir, '--json')
        self.assertEqual(result.returncode, 1)
        self.assertEqual((record['version'], record['source'], record['decision']), (1, 'staged', 'held'))
        self.assertEqual(record['reasons'], ['private_word'])
        self.assertTrue(record['complete'])
        self.assertEqual(record['findings']['private_word'], 1)
        self.assertEqual((record['added_lines'], record['new_paths']), (1, 1))
        self.assertEqual(record['policy_mode'], 'default')
        self.assert_private(result)

    def test_offline_and_live_json_share_the_same_inspection_shape(self):
        self.assertTrue(hook.install(self.repo_dir)[0])
        for args in (('check', '--all', '-C', self.repo_dir, '--json'),
                     ('check', '--live', '-C', self.repo_dir, '--json', 'main')):
            with self.subTest(args=args):
                result, record = self.command(*args)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(record['version'], 1)
                self.assertEqual(record['decision'], 'passed')
                self.assertEqual(record['commits'], 1)
                self.assertIn(record['source'], ('history', 'preview'))
                self.assertIn('receiver_listing', record)
                self.assert_private(result)

    def test_live_json_supports_a_destination_collection(self):
        self.assertTrue(hook.install(self.repo_dir)[0])
        self.git(self.repo_dir, 'branch', 'side')
        _, record = self.command('check', '--live', '-C', self.repo_dir, '--json', 'main', 'side')
        self.assertEqual(len(record['destinations']), 1)
        self.assertEqual(record['destinations'][0]['ref_updates'], 2)

    def test_invalid_arguments_and_git_failures_are_incomplete_json(self):
        result, record = self.command('check', '--staged', '--json', '-C', self.repo_dir, 'HEAD')
        self.assertEqual((result.returncode, record['decision']), (2, 'incomplete'))
        self.assertEqual(record['reasons'], ['invalid_arguments'])
        self.assertEqual(record['source'], 'staged')
        result, record = self.command('check', '--all', '--json', '-C', self.repo_dir, 'missing-ref')
        self.assertEqual(result.returncode, 2)
        self.assertEqual(record['decision'], 'incomplete')
        self.assert_private(result, 'missing-ref')

    def test_status_json_supports_strict_release_and_multiple_repositories(self):
        other = self.repo('other')
        self.commit(other, {'notes': 'ready\n'})
        self.git(other, 'remote', 'add', 'origin', self.receiver)
        for repo in (self.repo_dir, other):
            self.assertTrue(hook.install(repo)[0])
            set_destination(repo, 'origin', 'release')
        for args in (('status', '--json', self.repo_dir, other),
                     ('status', '--strict', '--json', self.repo_dir, other),
                     ('status', '--release', 'origin', '--json', self.repo_dir)):
            with self.subTest(args=args):
                result, record = self.command(*args)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertEqual((record['version'], record['source'], record['decision']), (1, 'status', 'passed'))
                self.assertTrue(record['repositories'])
                for repository in record['repositories']:
                    self.assertIn('hook_health', repository)
                    self.assertIn('word_list_available', repository)
                    self.assertNotIn('path', repository)
                    self.assertNotIn('remote', repository)
                self.assert_private(result)

    def test_status_json_keeps_report_health_and_operational_exit_semantics(self):
        result, record = self.command('status', '--json', self.repo_dir)
        self.assertEqual((result.returncode, record['decision']), (0, 'held'))
        self.assertIn('hook_unhealthy', record['reasons'])
        result, record = self.command('status', '--strict', '--json', self.repo_dir)
        self.assertEqual(result.returncode, 1)
        self.git(self.repo_dir, 'config', 'telonion.holdCredits', 'not-a-boolean')
        result, record = self.command('status', '--json', self.repo_dir)
        self.assertEqual((result.returncode, record['decision']), (2, 'incomplete'))
        self.assert_private(result)

    def test_directory_json_remains_the_version_1_publisher_contract(self):
        stage = Path(self.box, 'stage')
        stage.mkdir()
        target = 'cloudflare-pages/' + 'a' * 32 + '/example/production/main'
        result, record = self.command('check', '-C', self.repo_dir, '--directory', str(stage),
                                      '--destination', target, '--json')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(record['source'], 'directory')
        self.assertIn('tree_digest', record)
        self.assertNotIn('findings', record)


class PolicyLint(Box):
    def setUp(self):
        super().setUp()
        self.repo_dir = self.repo()

    def command(self, *args):
        return subprocess.run([sys.executable, BIN, *args], cwd=self.box, capture_output=True, text=True)

    def test_lint_separates_regex_warnings_from_valid_policy(self):
        self.words('quokka[\n[alpha&&beta]\ninclude: extra-list\ninclude: extra-list\n')
        Path(self.box, 'extra-list').write_text('allow: quokka-free\ninclude: words.txt\n')
        result = self.command('words', '--lint', '--json', '-C', self.repo_dir)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, '')
        record = json.loads(result.stdout)
        self.assertEqual((record['version'], record['source'], record['decision']), (1, 'words', 'passed'))
        self.assertGreaterEqual(record['warning_count'], 3)
        self.assertEqual(record['failure_count'], 0)
        codes = {issue['code'] for issue in record['warnings']}
        self.assertIn('literal_fallback', codes)
        self.assertIn('duplicate_include', codes)
        self.assertIn('include_cycle', codes)
        for hidden in ('quokka', 'alpha', 'extra-list', 'words.txt'):
            self.assertNotIn(hidden, result.stdout)

    def test_lint_reports_unavailable_policy_and_invalid_settings_without_values(self):
        self.words('include: missing-private-list\n')
        self.git(self.repo_dir, 'config', 'telonion.transferHook', 'invalid-value')
        result = self.command('words', '--lint', '--json', '-C', self.repo_dir)
        self.assertEqual(result.returncode, 2)
        record = json.loads(result.stdout)
        self.assertEqual(record['decision'], 'incomplete')
        self.assertGreaterEqual(record['failure_count'], 2)
        self.assertNotIn('missing-private-list', result.stdout)
        self.assertNotIn('invalid-value', result.stdout)

    def test_lint_checks_required_sources_and_publish_exact_entries(self):
        self.words('# empty\n')
        self.git(self.repo_dir, 'config', 'telonion.requiredWordList', 'main')
        Path(self.repo_dir, '.git/info/telonion-words').write_text('publish-exact: not-json\n')
        result = self.command('words', '--lint', '-C', self.repo_dir)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn('not-json', result.stdout + result.stderr)
        self.assertIn('failure', result.stdout)
