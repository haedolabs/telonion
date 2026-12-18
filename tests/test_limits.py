"""Bounded interactive findings, with exact unlimited reads retained for other callers."""
import os
import unittest
from unittest.mock import patch

from _helpers import TOKEN, Box
from telonion import credits, hook, receipts, results
from telonion.scan import FindingLimit, read_commit, read_push, read_words


class FindingLimits(Box):
    def setUp(self):
        super().setUp()
        self.words('quokka\n')
        self.r = self.repo()
        self.stage(self.r, {'notes.txt': ''.join(f'quokka {n}\n' for n in range(4))})

    def assert_private_limit(self, reading):
        self.assertEqual(len(reading['private']), 2)
        self.assertEqual(reading['finding_counts']['private_word'], 2)
        self.assertEqual(reading['finding_truncated'], ['private'])
        self.assertNotIn('quokka 2', repr(reading))
        self.assertEqual(results.inspection('staged', reading)['finding_truncated'], ['private_word'])

    def test_staged_limit_is_conclusive_and_bounded(self):
        with self.assertRaises(FindingLimit) as caught:
            read_commit(self.r, read_words(self.r), finding_limit=2)
        self.assert_private_limit(caught.exception.reading)

    def test_push_limit_returns_the_same_partial_result_contract(self):
        self.git(self.r, 'commit', '-qm', 'matches')
        with self.assertRaises(FindingLimit) as caught:
            read_push(self.r, ['HEAD'], [], read_words(self.r), tag_refs=(), finding_limit=2)
        self.assert_private_limit(caught.exception.reading)
        receipt = receipts.inspection_record('hook', 'origin', 1, {'private'}, caught.exception.reading,
                                             'default', True)
        self.assertEqual(receipt['finding_truncated'], ['private'])
        self.assertEqual(results.from_receipt(receipt)['finding_truncated'], ['private_word'])

    def test_unlimited_reads_keep_every_finding(self):
        reading = read_commit(self.r, read_words(self.r))
        self.assertEqual(len(reading['private']), 4)
        self.assertEqual(reading['finding_counts']['private_word'], 4)
        self.assertEqual(reading['finding_truncated'], [])
        self.assertNotIn('finding_truncated', results.inspection('staged', reading))

    def test_exact_limit_stops_before_a_clean_remainder(self):
        message = 'quokka one\nquokka two\n' + 'clean\n' * 10000
        with self.assertRaises(FindingLimit) as caught:
            read_commit(self.r, read_words(self.r), staged=False, message=message, finding_limit=2)
        self.assertEqual(caught.exception.reading['finding_truncated'], ['private'])

    def test_limit_does_not_depend_on_retaining_excerpts(self):
        with self.assertRaises(FindingLimit) as caught:
            read_commit(self.r, read_words(self.r), staged=False, message='quokka one\nquokka two\n',
                        collect=False, finding_limit=1)
        reading = caught.exception.reading
        self.assertEqual(reading['private'], [])
        self.assertEqual(reading['finding_counts']['private_word'], 1)
        self.assertEqual(reading['finding_truncated'], ['private'])

    def test_a_line_that_reaches_one_limit_keeps_its_other_finding(self):
        for collect in (True, False):
            with self.subTest(collect=collect), self.assertRaises(FindingLimit) as caught:
                read_commit(self.r, read_words(self.r), staged=False, message=f'quokka {TOKEN}\nquokka later\n',
                            collect=collect, finding_limit=1)
            reading = caught.exception.reading
            self.assertEqual(reading['finding_counts']['private_word'], 1)
            self.assertEqual(reading['finding_counts']['credential'], 1)
            self.assertEqual(reading['finding_truncated'], ['credential', 'private'])
            self.assertEqual(len(reading['credentials']), int(collect))
            self.assertNotIn(TOKEN, repr(reading))

    def test_the_commit_hook_reports_a_credential_on_the_line_that_reaches_the_limit(self):
        self.stage(self.r, {'notes.txt': f'quokka 0\nquokka {TOKEN}\nquokka 2\n'})
        with patch.object(hook, 'LIMIT', 2):
            code, lines = hook.commit_hook('pre-commit', [], repo=self.r)
        output = '\n'.join(lines)
        self.assertEqual(code, 1)
        self.assertIn('credential (a GitHub token): notes.txt:2: [private] [credential]', output)
        self.assertIn('A credential belongs in no commit', output)
        self.assertNotIn('notes.txt:3', output)
        self.assertNotIn(TOKEN, output)

    def test_a_file_name_that_reaches_one_limit_keeps_its_other_findings(self):
        os.remove(os.path.join(self.r, 'notes.txt'))
        self.stage(self.r, {'quokka/id_rsa': 'clean\n'})
        self.git(self.r, 'add', '-A')
        with self.assertRaises(FindingLimit) as caught:
            read_commit(self.r, read_words(self.r), finding_limit=1)
        reading = caught.exception.reading
        self.assertEqual(reading['finding_counts']['private_word'], 1)
        self.assertEqual(reading['finding_counts']['credential'], 1)

    def test_a_message_line_that_reaches_one_limit_keeps_its_credit(self):
        repo = self.repo('credited')
        self.commit(repo, {'clean.txt': 'clean\n'}, message='Generated with quokka\nquokka later')
        with self.assertRaises(FindingLimit) as caught:
            read_push(repo, ['HEAD'], [], read_words(repo), credit_check=credits.in_message, finding_limit=1)
        reading = caught.exception.reading
        self.assertEqual(reading['finding_counts']['private_word'], 1)
        self.assertEqual(reading['finding_counts']['credit_line'], 1)
        self.assertEqual(len(reading['credits']), 1)
        self.assertEqual(reading['finding_truncated'], ['credit', 'private'])

    def test_the_message_hook_reports_a_credit_when_private_words_reach_the_limit(self):
        self.git(self.r, 'config', 'telonion.holdCredits', 'true')
        message = os.path.join(self.box, 'credited-message')
        with open(message, 'w') as f:
            f.write('quokka\nGenerated with Example\n')
        with patch.object(hook, 'LIMIT', 1):
            code, lines = hook.commit_hook('commit-msg', [message], repo=self.r)
        output = '\n'.join(lines)
        self.assertEqual(code, 1)
        self.assertIn('private word: commit message', output)
        self.assertIn('commit message line 2', output)

    def test_a_limit_below_one_still_needs_a_finding(self):
        os.remove(os.path.join(self.r, 'notes.txt'))
        self.stage(self.r, {'clean.txt': 'clean\n'})
        self.git(self.r, 'add', '-A')
        reading = read_commit(self.r, read_words(self.r), finding_limit=0)
        self.assertEqual(reading['finding_truncated'], [])
        self.assertEqual(reading['finding_counts']['private_word'], 0)

    def test_credit_limit_accumulates_without_excerpt_collection(self):
        repo = self.repo('credit-history')
        self.commit(repo, {'clean.txt': 'clean\n'})
        for _ in range(2):
            self.git(repo, 'commit', '--allow-empty', '-qm', 'Generated with Example\n' * 20)
        with self.assertRaises(FindingLimit) as caught:
            read_push(repo, ['HEAD'], [], credit_check=credits.in_message, collect=False, finding_limit=30)
        reading = caught.exception.reading
        self.assertEqual(reading['finding_counts']['credit_line'], 30)
        self.assertEqual(reading['finding_truncated'], ['credit'])

    def test_partial_opaque_inventory_survives_an_early_hold(self):
        os.remove(os.path.join(self.r, 'notes.txt'))
        for number in range(4):
            with open(os.path.join(self.r, f'asset-{number}.bin'), 'wb') as f:
                f.write(b'\0quokka ' + str(number).encode() + b'\n')
        self.git(self.r, 'add', '-A')
        self.git(self.r, 'commit', '-qm', 'opaque matches')
        with self.assertRaises(FindingLimit) as caught:
            read_push(self.r, ['HEAD'], [], read_words(self.r), tag_refs=(), finding_limit=2)
        self.assertEqual(len(caught.exception.reading['opaque']), 1)

    def test_exact_credit_limit_does_not_claim_another_finding_exists(self):
        self.git(self.r, 'config', 'telonion.holdCredits', 'true')
        message = os.path.join(self.box, 'exact-message')
        with open(message, 'w') as f:
            f.write('Generated with Example\n' * 2)
        with patch.object(hook, 'LIMIT', 2):
            code, lines = hook.commit_hook('commit-msg', [message], repo=self.r)
        self.assertEqual(code, 1)
        self.assertNotIn('and more', '\n'.join(lines))

    def test_commit_message_credits_and_output_stop_at_the_limit(self):
        self.git(self.r, 'config', 'telonion.holdCredits', 'true')
        message = os.path.join(self.box, 'message')
        with open(message, 'w') as f:
            f.write(''.join(f'Assisted-by: Example {n}\n' for n in range(4)))
        with patch.object(hook, 'LIMIT', 2):
            code, lines = hook.commit_hook('commit-msg', [message], repo=self.r)
        self.assertEqual(code, 1)
        output = '\n'.join(lines)
        self.assertIn('commit message line 2', output)
        self.assertNotIn('commit message line 3', output)
        self.assertIn('inspection stopped at the finding limit', output)
        self.assertEqual(len(credits.in_message('Generated by: one\nGenerated by: two\n', limit=1)), 1)

if __name__ == '__main__':
    unittest.main()
