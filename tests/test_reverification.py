"""Prepared-release reverification against an expected destination and exact tree."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from _helpers import BIN, Box


class Reverification(Box):
    def setUp(self):
        super().setUp()
        self.words('sandpiper\n')
        self.repo_dir = self.repo()
        self.stage_dir = Path(self.box, 'stage')
        self.stage_dir.mkdir()
        (self.stage_dir / 'page').write_text('ready\n')
        self.target = 'cloudflare-pages/' + 'a' * 32 + '/example/production/main'
        enroll = self.command('destination', '-C', self.repo_dir, '--publish', self.target)
        self.assertEqual(enroll.returncode, 0)

    def command(self, *args):
        return subprocess.run([sys.executable, BIN, *args], cwd=self.box, capture_output=True, text=True)

    def check(self, *expected, directory=None):
        result = self.command('check', '-C', self.repo_dir, '--directory', str(directory or self.stage_dir),
                              '--destination', self.target, '--json', *expected)
        self.assertEqual(result.stderr, '')
        self.assertEqual(len(result.stdout.splitlines()), 1)
        return result, json.loads(result.stdout)

    def digest(self):
        result, record = self.check()
        self.assertEqual(result.returncode, 0)
        return record['destination_id'], record['tree_digest']

    def test_identical_tree_and_malformed_expectations(self):
        destination, tree = self.digest()
        result, record = self.check('--expect-destination-id', destination, '--expect-tree-digest', tree)
        self.assertEqual((result.returncode, record['decision']), (0, 'passed'))
        for option, value in (('--expect-destination-id', 'sha256:xyz'), ('--expect-tree-digest', tree[:-2])):
            result, record = self.check(option, value)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(record['reasons'], ['invalid_arguments'])
            self.assertIsNone(record['tree_digest'])

    def test_single_byte_rename_addition_removal_and_empty_directory_changes(self):
        destination, tree = self.digest()
        expected = ('--expect-destination-id', destination, '--expect-tree-digest', tree)
        page = self.stage_dir / 'page'
        original = page.read_bytes()
        page.write_bytes(original + b'x')
        result, record = self.check(*expected)
        self.assertEqual((result.returncode, record['reasons']), (1, ['tree_mismatch']))
        page.write_bytes(original)
        self.assertEqual(self.check(*expected)[0].returncode, 0)
        page.rename(self.stage_dir / 'renamed')
        self.assertEqual(self.check(*expected)[1]['reasons'], ['tree_mismatch'])
        (self.stage_dir / 'renamed').rename(page)
        added = self.stage_dir / 'added'
        added.write_text('new\n')
        self.assertEqual(self.check(*expected)[1]['reasons'], ['tree_mismatch'])
        added.unlink()
        empty = self.stage_dir / 'empty'
        empty.mkdir()
        self.assertEqual(self.check(*expected)[1]['reasons'], ['tree_mismatch'])
        empty.rmdir()
        self.assertEqual(self.check(*expected)[0].returncode, 0)
        page.unlink()
        self.assertEqual(self.check(*expected)[1]['reasons'], ['tree_mismatch'])

    def test_destination_mismatch_and_withdrawn_approval_remain_complete_holds(self):
        destination, tree = self.digest()
        other = destination[:-1] + ('0' if destination[-1] != '0' else '1')
        result, record = self.check('--expect-destination-id', other, '--expect-tree-digest', tree)
        self.assertEqual((result.returncode, record['decision']), (1, 'held'))
        self.assertEqual(record['reasons'], ['destination_mismatch'])
        self.assertEqual(record['tree_digest'], tree)
        self.assertEqual(self.command('destination', '-C', self.repo_dir, '--publish', self.target,
                                      '--remove').returncode, 0)
        result, record = self.check('--expect-destination-id', destination, '--expect-tree-digest', tree)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(record['reasons'], ['destination_unapproved'])

    def test_policy_change_and_incomplete_read_take_precedence_over_expectations(self):
        destination, tree = self.digest()
        expected = ('--expect-destination-id', destination, '--expect-tree-digest', tree)
        self.words('include: missing-policy-list\n')
        result, record = self.check(*expected)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(record['reasons'], ['policy_unavailable'])
        self.assertNotIn('missing-policy-list', result.stdout)
        self.words('sandpiper\n')
        from telonion import directory
        with patch.object(directory, 'read_file', side_effect=PermissionError('unreadable')):
            record, _ = directory.inspect_directory(self.repo_dir, self.stage_dir, self.target,
                                                    expected_destination=destination, expected_tree=tree)
        self.assertEqual((record['decision'], record['reasons'], record['tree_digest']),
                         ('incomplete', ['directory_unreadable'], None))
