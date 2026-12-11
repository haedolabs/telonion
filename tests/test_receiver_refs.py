"""Supplemental push stop refs come from the receiver Git named."""
import os
from pathlib import Path
from unittest.mock import patch

from _helpers import Box
from telonion import hook, scan


class ReceiverRefs(Box):
    def setUp(self):
        super().setUp()
        os.environ.update(GIT_TEMPLATE_DIR='', GIT_ALLOW_PROTOCOL='file')
        self.source = self.repo()
        self.fetch, self.receiver = self.bare('fetch.git'), self.bare('receiver.git')
        self.git(self.source, 'remote', 'add', 'origin', self.fetch)
        self.git(self.source, 'remote', 'set-url', '--push', 'origin', '../receiver.git')
        self.remote_ids = {}
        for path in (self.fetch, self.receiver):
            sample = Path(self.box, 'sample')
            sample.write_text(Path(path).name)
            oid = self.git(path, 'hash-object', '-w', str(sample)).strip()
            self.git(path, 'update-ref', 'refs/tags/sample', oid)
            self.remote_ids[path] = oid

    def scan_bounds(self, location, repo=None):
        old, tip = '1' * 40, '2' * 40
        refs = f'refs/tags/sample {tip} refs/tags/sample {old}\n'
        notes = []
        with patch.object(hook, 'read_push', return_value={}) as read:
            with patch.object(hook, 'present', return_value=[old]):
                hook._read_updates(repo or self.source, refs, 'origin', location, None, [], notes)
        return read.call_args.args[2], notes

    def test_split_remote_uses_the_receiver_from_the_worktree_root(self):
        nested = Path(self.source, 'nested')
        nested.mkdir()
        location = self.git(self.source, 'remote', 'get-url', '--push', 'origin').removesuffix('\n')
        bounds, notes = self.scan_bounds(location, str(nested))
        self.assertEqual(bounds, ['1' * 40, self.remote_ids[self.receiver]])
        self.assertEqual(notes, [])

    def test_a_detached_head_still_requires_a_bound_default_remote(self):
        git = scan.git

        def detached(repo, *args, **kwargs):
            if args == ('branch', '--show-current'):
                return b''
            return git(repo, *args, **kwargs)

        with patch.object(scan, 'git', detached):
            bounds, notes = self.scan_bounds(self.receiver)
        default = self.git(self.source, '-c', 'remote.origin.url=', '-c', f'remote.origin.url={self.receiver}',
                           'ls-remote', '--get-url').removesuffix('\n')
        if default == self.receiver:
            self.assertEqual(bounds, ['1' * 40, self.remote_ids[self.receiver]])
            self.assertEqual(notes, [])
        else:
            self.assertEqual(bounds, [])
            self.assertEqual(notes, ['could not list the remote refs; the full outgoing history was read'])

    def test_a_fetch_name_is_not_evidence_about_a_relative_receiver(self):
        bounds, notes = self.scan_bounds('origin')
        self.assertEqual(bounds, [])
        self.assertEqual(notes, ['could not list the remote refs; the full outgoing history was read'])

    def test_a_second_url_expansion_cannot_supply_stop_refs(self):
        self.git(self.source, 'config', f'url.{self.fetch}.insteadOf', self.receiver)
        bounds, notes = self.scan_bounds(self.receiver)
        self.assertEqual(bounds, [])
        self.assertEqual(notes, ['could not list the remote refs; the full outgoing history was read'])

    def test_an_equivalent_relative_location_still_identifies_the_receiver(self):
        relative = os.path.relpath(self.receiver, self.source)
        self.git(self.source, 'config', f'url.{relative}.insteadOf', self.receiver)
        bounds, notes = self.scan_bounds(self.receiver)
        self.assertEqual(bounds, ['1' * 40, self.remote_ids[self.receiver]])
        self.assertEqual(notes, [])

    def test_a_home_relative_receiver_is_listed_as_git_interprets_it(self):
        bounds, notes = self.scan_bounds('~/receiver.git')
        self.assertEqual(bounds, ['1' * 40, self.remote_ids[self.receiver]])
        self.assertEqual(notes, [])

    def test_the_listing_must_identify_itself_even_after_a_matching_resolution(self):
        git = scan.git
        for source in (b'', b'From ' + os.fsencode(self.fetch) + b'\n', b'additional diagnostic\n'):
            def answer(repo, *args, **kwargs):
                result = git(repo, *args, **kwargs)
                if kwargs.get('with_stderr'):
                    return result[0], source
                return result

            with patch.object(scan, 'git', answer):
                bounds, notes = self.scan_bounds(self.receiver)
            self.assertEqual(bounds, [])
            self.assertEqual(notes, ['could not list the remote refs; the full outgoing history was read'])

    def test_an_incomplete_listing_cannot_supply_stop_refs(self):
        git = scan.git

        def incomplete(repo, *args, **kwargs):
            result = git(repo, *args, **kwargs)
            if kwargs.get('with_stderr'):
                return b'incomplete\trefs/tags/sample\n', result[1]
            return result

        with patch.object(scan, 'git', incomplete):
            bounds, notes = self.scan_bounds(self.receiver)
        self.assertEqual(bounds, [])
        self.assertEqual(notes, ['could not list the remote refs; the full outgoing history was read'])

    def test_an_unavailable_receiver_still_reads_full_history(self):
        bounds, notes = self.scan_bounds('../absent.git')
        self.assertEqual(bounds, [])
        self.assertEqual(notes, ['could not list the remote refs; the full outgoing history was read'])
