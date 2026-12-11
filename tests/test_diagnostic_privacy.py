"""Finding excerpts and locations, using fictional text and a local index."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from unittest.mock import patch

from _helpers import BIN, Box
from telonion import credits, destinations, hook, scan


class DiagnosticPrivacy(Box):
    def setUp(self):
        super().setUp()
        self.r = self.repo()
        self.words('plover\n^orchard[.]txt$\n^marigold$\n^crocus$\n^refs/heads/quiet-pond$\n')

    def command(self, *args):
        result = subprocess.run([sys.executable, BIN, *args], cwd=self.box, capture_output=True, text=True)
        return result.returncode, result.stdout + result.stderr

    def test_key_boundaries_hide_the_whole_field_in_every_excerpt(self):
        begin, end = ('-----' + side + ' PRIVATE KEY-----' for side in ('BEGIN', 'END'))
        record = json.dumps({'note': begin + '\nplover paper leaves\n' + end})
        message = '\n'.join((record, 'plover paper leaves ' + end, 'A plover rests.'))
        words = scan.read_words(self.r)
        for text in (record, 'paper leaves ' + end, begin + ' paper leaves'):
            self.assertEqual(scan.cleaner(None)(text), '[credential]')
            spans = [(start, stop, 'credential') for start, stop in scan.credential_spans(text)[1]]
            self.assertEqual(scan.mask(text, spans), '[credential]')
        reading = scan.read_commit(self.r, words, staged=False, message=message)
        self.assertEqual([text for _, text in reading['private']], ['[credential]', '[credential]', 'A [private] rests.'])
        self.assertIn(('commit message', 'a private key', '[credential]'), reading['credentials'])
        code, output = self.command('check', '-C', self.r, '--staged', '-m', message)
        self.assertEqual(code, 1)
        self.assertIn('a private key: commit message: [credential]', output)
        self.assertIn('A [private] rests.', output)
        self.assertNotIn('paper leaves', output)

    def test_line_locations_mask_the_original_staged_and_committed_path(self):
        begin = '-----BEGIN ' + 'PRIVATE KEY-----'
        self.stage(self.r, {'orchard.txt': 'A plover rests.\n' + begin + ' paper leaves\n'})
        words = scan.read_words(self.r)
        staged = scan.read_commit(self.r, words)
        tree = self.git(self.r, 'write-tree').strip()
        oid = self.git(self.r, 'commit-tree', tree, '-m', 'Notes').strip()
        stored = scan.read_push(self.r, [oid], words=words, tag_refs=())
        for reading, prefix in ((staged, ''), (stored, oid[:7] + ' ')):
            self.assertIn((prefix + '[private]:1', 'A [private] rests.'), reading['private'])
            self.assertIn((prefix + '[private]:2', 'a private key', '[credential]'), reading['credentials'])
            self.assertNotIn('orchard.txt', repr(reading))
            self.assertNotIn('paper leaves', repr(reading))
        for code, output in (self.command('check', '-C', self.r, '--staged'),
                             hook.commit_hook('pre-commit', [], repo=self.r)):
            self.assertEqual(code, 1)
            self.assertNotIn('orchard.txt', str(output))
            self.assertNotIn('paper leaves', str(output))

    def test_observed_key_blocks_withhold_interior_excerpts_but_keep_the_next_line(self):
        begin, end = ('-----' + side + ' PRIVATE KEY-----' for side in ('BEGIN', 'END'))
        body = '\n'.join((begin, 'plover paper leaves', end, 'A plover rests.'))
        self.stage(self.r, {'notes': body})
        reading = scan.read_commit(self.r, scan.read_words(self.r), message=body)
        for location in ('notes:2', 'commit message'):
            self.assertIn((location, '[credential]'), reading['private'])
        self.assertIn(('notes:4', 'A [private] rests.'), reading['private'])
        self.assertIn(('commit message', 'A [private] rests.'), reading['private'])
        self.assertNotIn('paper leaves', repr(reading))

    def test_tag_name_is_masked_in_private_credential_and_credit_locations(self):
        tags = [('a' * 40, 'marigold', 'plover', '-----BEGIN ' + 'PRIVATE KEY-----\nAssisted-by: Reader')]
        with patch.object(scan, 'tag_records', return_value=tags):
            reading = scan.read_push(self.r, [], words=scan.read_words(self.r), credit_check=credits.in_message)
        self.assertIn(('tag [private]', '[private]'), reading['private'])
        self.assertIn(('tag [private] tagger', '[private]'), reading['private'])
        self.assertIn(('tag [private]', 'a private key', '[credential]'), reading['credentials'])
        self.assertEqual(reading['credits'], [('tag [private] message line 2', 'an Assisted-by line')])
        self.assertNotIn('marigold', repr(reading))
        with patch.object(credits, 'tag_records', return_value=tags):
            self.assertEqual(credits.in_push(self.r, []), reading['credits'])

    def test_remote_ref_and_tip_labels_are_masked_before_formatting(self):
        refs = f'(delete) {scan.ZERO} refs/heads/quiet-pond {"a" * 40}\n'
        code, lines, record = hook.inspect_push(['marigold', self.r], refs, self.r, preview=True)
        self.assertEqual(code, 1)
        output = '\n'.join(lines)
        self.assertIn('the push to [private] is stopped', output)
        self.assertIn('the push deletes [private] on [private]', output)
        self.assertEqual(record['destination'], '[private]')
        self.assertNotIn('marigold', output)
        self.assertNotIn('quiet-pond', output)

        self.commit(self.r, {'notes': 'First edition.\n'})
        self.git(self.r, 'branch', 'crocus')
        code, output = self.command('check', '-C', self.r, '--remote', 'marigold', 'crocus')
        self.assertEqual(code, 0)
        self.assertIn('1 commit', output)
        self.assertIn('offline estimate for [private]', output)
        self.assertNotIn('marigold', output)
        self.assertNotIn('crocus', output)

    def test_policy_paths_and_destination_names_stay_masked_in_status_and_hook_advice(self):
        self.words_file = os.environ['TELONION_WORDS'] = os.path.join(self.box, 'river-catalog')
        own = Path(scan.own_words_path(self.r))
        own.write_text('plover\n')
        self.words(f'^{re.escape(self.words_file)}$\n^~/repo/[.]git/info/telonion-words$\n^marigold$\n')
        self.git(self.r, 'config', 'telonion.destination', 'marigold removed ' + 'a' * 64)
        self.stage(self.r, {'notes': 'A plover rests.\n'})
        for code, output in (self.command('status', self.r), self.command('words', '-C', self.r)):
            self.assertEqual(code, 0)
            self.assertIn('[private]', output)
            self.assertNotIn('river-catalog', output)
            self.assertNotIn('~/repo/.git/info/telonion-words', output)
            self.assertNotIn('marigold', output)
        code, lines = hook.commit_hook('pre-commit', [], repo=self.r)
        self.assertEqual(code, 1)
        self.assertIn('word list ([private])', '\n'.join(lines))
        self.assertIn('in its own ([private])', '\n'.join(lines))

    def test_management_diagnostics_clean_fields_before_adding_explanations(self):
        self.words(f'^{re.escape(self.words_file)}$\n^marigold$\n')
        code, output = self.command('words', '-C', self.r, '--init')
        self.assertEqual(code, 1)
        self.assertIn('already at [private]', output)
        self.assertNotIn('words.txt', output)
        self.git(self.r, 'config', 'telonion.destination', 'marigold removed ' + 'a' * 64)
        self.assertEqual(destinations.describe_destinations(self.r), '[private] (removed)')

    def test_status_masks_the_requested_repository_before_expanding_its_path(self):
        self.words('^repo$\n')
        result = subprocess.run([sys.executable, BIN, 'status', 'repo'], cwd=self.box, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.stdout.startswith('[private]:'))
        self.assertNotIn('~/repo:', result.stdout)

    def test_hook_management_refusal_masks_the_configured_hook_folder(self):
        folder = os.path.join(self.box, 'reed-hooks')
        self.words('^' + re.escape(folder) + '$\n')
        with patch.object(hook, 'state', return_value={'path': self.r, 'hooks_path': folder}):
            done, message = hook.install(self.r)
        self.assertFalse(done)
        self.assertIn('core.hooksPath is set ([private])', message)
        self.assertNotIn('reed-hooks', message)
        self.assertFalse(os.path.exists(folder))
