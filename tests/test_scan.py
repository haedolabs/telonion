"""The reading of a push: private words and credentials in every commit the remote does not hold, each on its own;
the reading of the next commit; and the word lists, with the files they include."""
import io
import os
import unittest
from unittest.mock import patch

from _helpers import TOKEN, Box
from telonion import scan
from telonion.scan import GitError, Words, credential_spans, fetched, own_words_path, read_commit, read_push, read_words

WORDS = '# a note\npat\nsample\n\\bzephyr\\b\nproject-x\nallow: zephyr-free\nallow: sample\\.org/pat\n'


class PrivateWords(Box):
    def setUp(self):
        super().setUp()
        self.words(WORDS)
        self.r, self.origin = self.repo(), self.bare()
        self.commit(self.r, {'a.txt': 'old line written by Pat Sample\n'}, 'first')

    def read(self, words=True):
        return read_push(self.r, ['HEAD'], fetched(self.r, 'origin'), Words.read(self.words_file) if words else None)

    def first_push(self):
        self.git(self.r, 'remote', 'add', 'origin', self.origin)
        self.git(self.r, 'push', '-q', 'origin', 'main')

    def test_before_the_first_push_every_commit_is_read(self):
        self.assertIn('old line written by [private] [private]', [x for _, x in self.read()['private']])

    def test_after_it_only_what_the_remote_lacks(self):
        self.first_push()
        with open(os.path.join(self.r, 'a.txt'), 'a') as f:
            f.write('this is zephyr-free and fine\nthe zephyr notes\nsee sample.org/pat for more\n')
        self.commit(self.r, {'project-x-notes.md': 'nothing here\n'}, 'notes for Pat')
        r = self.read()
        texts, wheres = [x for _, x in r['private']], [w for w, _ in r['private']]
        self.assertFalse(any('old line' in x for x in texts), 'a line already on the remote was read again')
        self.assertIn('the [private] notes', texts)
        self.assertFalse(any('free' in x or 'sample.org' in x for x in texts), 'allowed text was a hit')
        self.assertIn('[private]-notes.md', texts, 'a new file whose name holds a word')
        self.assertTrue(any(w.startswith('commit ') for w in wheres), 'the commit message')
        self.assertEqual((r['lines'], r['files'], r['commits']), (4, 1, 1))

    def test_no_list_is_no_reading(self):
        self.assertEqual(self.read(words=False)['private'], [])
        self.assertIsNone(Words.read(os.path.join(self.box, 'none.txt')))
        os.makedirs(os.path.join(self.box, 'a-folder'))
        with self.assertRaises(OSError):
            Words.read(os.path.join(self.box, 'a-folder'))

    def test_a_word_stays_in_the_commit_that_added_it(self):
        self.first_push()
        first = self.commit(self.r, {'b.txt': 'zephyr in one commit\n'}, 'add')
        self.commit(self.r, {'b.txt': 'replaced in the next\n'}, 'replace')
        self.assertIn(f'{first[:7]} b.txt:1', [w for w, _ in self.read()['private']])

    def test_a_file_added_under_a_word_and_renamed_later(self):
        self.first_push()
        self.commit(self.r, {'project-x.md': 'a\n'}, 'file')
        self.git(self.r, 'mv', 'project-x.md', 'plain.md')
        self.git(self.r, 'commit', '-q', '-m', 'rename')
        r = self.read()
        self.assertIn('[private].md', [x for _, x in r['private']])
        self.git(self.r, 'tag', 'handmade')
        self.assertEqual(self.read()['private'], r['private'], 'a tag at HEAD changed what was read')

    def test_what_the_diff_parser_must_not_skip(self):
        self.first_push()
        self.commit(self.r, {'résumé "q".txt': 'zephyr in a quoted name\n',
                             'p.txt': '++ a line that looks like a header\nzephyr after it\n'}, 'names')
        texts = [x for _, x in self.read()['private']]
        self.assertIn('[private] in a quoted name', texts)
        self.assertIn('[private] after it', texts)

    def test_a_line_written_in_a_merge(self):
        self.first_push()
        self.git(self.r, 'checkout', '-q', '-b', 'side', 'origin/main')
        self.commit(self.r, {'s.txt': 'one\n'}, 'side')
        self.git(self.r, 'checkout', '-q', 'main')
        self.git(self.r, 'merge', '-q', '--no-ff', '--no-commit', 'side')
        with open(os.path.join(self.r, 'merged.txt'), 'w') as f:
            f.write('zephyr written in the merge\n')
        self.git(self.r, 'add', '.')
        self.git(self.r, 'commit', '-q', '-m', 'merge')
        self.assertIn('[private] written in the merge', [x for _, x in self.read()['private']])

    def test_an_annotated_tag_on_a_new_commit(self):
        self.first_push()
        self.commit(self.r, {'t.txt': 'fine\n'}, 'fine')
        self.git(self.r, 'tag', '-a', 'v9', '-m', 'release for Pat')
        self.assertIn(('tag v9', 'release for [private]'), self.read()['private'])

    def test_author_and_committer(self):
        self.first_push()
        self.git(self.r, 'config', 'user.name', 'Pat Sample')
        self.commit(self.r, {'i.txt': 'fine\n'}, 'fine')
        wheres = [w for w, _ in self.read()['private']]
        self.assertTrue(any(w.endswith(' author') for w in wheres) and any(w.endswith(' committer') for w in wheres), wheres)

    def test_message_keeps_its_declared_encoding_and_git_abbreviation(self):
        self.words('café\n')
        self.git(self.r, 'config', 'core.abbrev', '12')
        message = os.path.join(self.box, 'message')
        with open(message, 'wb') as f:
            f.write('Notes from the café\n'.encode('iso-8859-1'))
        self.git(self.r, '-c', 'i18n.commitEncoding=ISO-8859-1', 'commit', '--allow-empty', '-q', '-F', message)
        short = self.git(self.r, 'rev-parse', '--short', 'HEAD').strip()
        self.assertEqual(self.read()['private'], [(f'commit {short}', 'Notes from the [private]')])

    def test_nothing_found_is_shown_in_full(self):
        self.first_push()
        self.commit(self.r, {'zephyr-plan.md': 'the zephyr plan, with Pat\n'}, 'zephyr notes')
        shown = ' '.join(f'{w} {x}' for w, x in self.read()['private']).lower()
        self.assertIn('[private]', shown)
        for word in ('zephyr', 'pat'):
            self.assertNotIn(word, shown)

    def test_a_line_that_is_not_a_pattern_is_plain_text(self):
        self.first_push()
        self.commit(self.r, {'z.txt': 'a [unclosed bracket here\n'})
        self.words('nothing-matches-this\n[unclosed\n')
        self.assertEqual([x for _, x in self.read()['private']], ['a [private] bracket here'])

    def test_a_failing_git_command_is_never_clean(self):
        os.makedirs(os.path.join(self.box, 'not-a-repo'))
        with self.assertRaises(GitError):
            read_push(os.path.join(self.box, 'not-a-repo'), ['HEAD'], [], Words.read(self.words_file))


class TrackedBytes(io.BytesIO):
    def __init__(self, data, truncate_large=False):
        super().__init__(data)
        self.large_reads, self.truncate_large = [], truncate_large

    def read(self, size=-1):
        if size > 64 * 1024:
            self.large_reads.append(size)
            if self.truncate_large:
                return b''
        return super().read(size)


class FakeBatch:
    def __init__(self, output):
        self.stdin, self.stdout = io.BytesIO(), output
        self.returncode, self.killed, self.waits = None, False, 0

    def wait(self):
        self.waits += 1
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed, self.returncode = True, -9


class TagReading(Box):
    def setUp(self):
        super().setUp()
        self.r = self.repo()
        self.base = self.commit(self.r, {'a.txt': 'plain\n'})

    def test_nested_lightweight_and_duplicate_tips_keep_tag_fields(self):
        self.git(self.r, 'tag', 'lightweight')
        self.git(self.r, 'tag', '-a', 'inner', '-m', 'inner message')
        inner = self.head(self.r, 'refs/tags/inner')
        self.git(self.r, 'tag', '-a', 'outer', '-m', 'outer message', inner)
        outer = self.head(self.r, 'refs/tags/outer')
        records = list(scan.tag_records(self.r, ['refs/tags/outer', outer, 'lightweight', self.base, inner]))
        self.assertEqual([(oid, name, body) for oid, name, _, body in records],
                         [(outer, 'outer', 'outer message\n'), (inner, 'inner', 'inner message\n')])
        self.assertTrue(all(tagger.startswith('T <t@example.org> ') for _, _, tagger, _ in records))

    def test_original_tag_objects_ignore_replacement_refs(self):
        self.git(self.r, 'tag', '-a', 'original', '-m', 'original message')
        original = self.head(self.r, 'refs/tags/original')
        self.git(self.r, 'tag', '-a', 'replacement', '-m', 'replacement message')
        replacement = self.head(self.r, 'refs/tags/replacement')
        self.git(self.r, 'replace', original, replacement)
        record, = scan.tag_records(self.r, [original])
        self.assertEqual((record[0], record[1], record[3]), (original, 'original', 'original message\n'))

    def test_non_commit_or_tag_targets_are_refused(self):
        blob = self.head(self.r, 'HEAD:a.txt')
        with self.assertRaisesRegex(GitError, 'other than a commit or a tag of a commit'):
            list(scan.tag_records(self.r, [blob]))

    def test_tag_messages_use_universal_newlines(self):
        raw = (f'object {self.base}\n'
               'type commit\n'
               'tag release\n'
               'tagger T <t@example.org> 0 +0000\n'
               '\nrelease\rGenerated with Example\r').encode()
        path = os.path.join(self.box, 'raw-tag')
        with open(path, 'wb') as f:
            f.write(raw)
        oid = self.git(self.r, 'hash-object', '-w', '-t', 'tag', path).strip()
        record, = scan.tag_records(self.r, [oid])
        self.assertEqual(record[3], 'release\nGenerated with Example\n')

    def test_unsupported_type_is_rejected_before_body_allocation(self):
        blob = self.head(self.r, 'HEAD:a.txt')
        output = TrackedBytes(f'{blob} blob {2 ** 63 - 1}\n'.encode(), truncate_large=True)
        batch = FakeBatch(output)
        with patch.object(scan, '_cat_file_batch', return_value=batch), self.assertRaises(GitError):
            list(scan.tag_records(self.r, [blob]))
        self.assertEqual(output.large_reads, [])
        self.assertTrue(batch.killed)
        self.assertEqual(batch.waits, 1)

    def test_commit_body_is_discarded_in_bounded_chunks(self):
        self.git(self.r, 'tag', '-a', 'v1', '-m', 'release')
        oid = self.head(self.r, 'refs/tags/v1')
        tag = self.git(self.r, 'cat-file', 'tag', oid).encode()
        commit = b'x' * (256 * 1024)
        framed = (f'{self.base} commit {len(commit)}\n'.encode() + commit + b'\n'
                  + f'{oid} tag {len(tag)}\n'.encode() + tag + b'\n')
        output = TrackedBytes(framed)
        batch = FakeBatch(output)
        with patch.object(scan, '_cat_file_batch', return_value=batch):
            records = list(scan.tag_records(self.r, [self.base, oid]))
        self.assertEqual([(oid, name) for oid, name, _, _ in records], [(oid, 'v1')])
        self.assertEqual(output.large_reads, [])
        self.assertFalse(batch.killed)

    def test_sha256_abbreviation_is_canonicalized_in_one_batch(self):
        repo = os.path.join(self.box, 'sha256')
        os.makedirs(repo)
        try:
            self.git(repo, 'init', '-q', '-b', 'main', '--object-format=sha256')
        except AssertionError:
            self.skipTest('Git does not support SHA-256 repositories')
        for key, value in (('user.email', 't@example.org'), ('user.name', 'T'), ('commit.gpgsign', 'false'),
                           ('tag.gpgsign', 'false')):
            self.git(repo, 'config', key, value)
        self.commit(repo, {'a.txt': 'plain\n'})
        self.git(repo, 'tag', '-a', 'release', '-m', 'release')
        oid = self.head(repo, 'refs/tags/release')
        prefix = oid[:40]
        self.assertEqual(len(oid), 64)
        calls = 0
        real_git, real_batch = scan.git, scan._cat_file_batch

        def counted_git(where, *args, **options):
            nonlocal calls
            if args and args[0] == 'cat-file':
                calls += 1
            return real_git(where, *args, **options)

        def counted_batch(where):
            nonlocal calls
            calls += 1
            return real_batch(where)

        with patch.object(scan, 'git', counted_git), patch.object(scan, '_cat_file_batch', counted_batch):
            records = list(scan.tag_records(repo, [prefix, oid]))
        self.assertEqual([(oid, name) for oid, name, _, _ in records], [(oid, 'release')])
        self.assertEqual(calls, 1)

        for framed in (f'{prefix} ambiguous\n'.encode(), f'{self.base} tag 0\n\n'.encode()):
            with self.subTest(framed=framed):
                batch = FakeBatch(TrackedBytes(framed))
                with patch.object(scan, '_cat_file_batch', return_value=batch), self.assertRaises(GitError):
                    list(scan.tag_records(repo, [prefix]))
                self.assertTrue(batch.killed)

    def test_many_annotations_share_one_git_batch_process(self):
        tags = []
        for number in range(40):
            name = f'v{number}'
            self.git(self.r, 'tag', '-a', name, '-m', f'release {number}')
            tags.append(self.head(self.r, f'refs/tags/{name}'))
        calls = 0
        real_git, real_batch = scan.git, scan._cat_file_batch

        def counted_git(repo, *args, **options):
            nonlocal calls
            if args and args[0] == 'cat-file':
                calls += 1
            return real_git(repo, *args, **options)

        def counted_batch(repo):
            nonlocal calls
            calls += 1
            return real_batch(repo)

        with patch.object(scan, 'git', counted_git), patch.object(scan, '_cat_file_batch', counted_batch):
            records = list(scan.tag_records(self.r, tags))
        self.assertEqual([name for _, name, _, _ in records], [f'v{n}' for n in range(40)])
        self.assertEqual(calls, 1)

    def test_incomplete_tag_object_stops_the_read(self):
        self.git(self.r, 'tag', '-a', 'v1', '-m', 'release')
        oid = self.head(self.r, 'refs/tags/v1')
        body = self.git(self.r, 'cat-file', 'tag', oid).encode()
        framed = f'{oid} tag {len(body)}\n'.encode() + body + b'\n'

        class ShortBatch:
            def __init__(self):
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO(framed[:-2])

            def wait(self):
                return 0

            def poll(self):
                return 0

            def kill(self):
                pass

        with patch.object(scan, '_cat_file_batch', return_value=ShortBatch()), self.assertRaises(GitError):
            list(scan.tag_records(self.r, [oid]))


class OwnList(Box):
    def test_a_repositorys_own_list_adds_words_and_allows_for_itself_alone(self):
        self.words('zephyr\n')
        a, b = self.repo('a'), self.repo('b')
        for r in (a, b):
            self.commit(r, {'n.txt': 'see zephyr-notes\na quokka here\nthe zephyr plan\n'})
        own = own_words_path(a)
        self.assertEqual(own, os.path.join(a, '.git', 'info', 'telonion-words'))
        with open(own, 'w') as f:
            f.write('allow: zephyr-notes\nquokka\n')
        hits = lambda r: sorted(x for _, x in read_push(r, ['HEAD'], [], read_words(r))['private'])
        self.assertEqual(hits(a), ['a [private] here', 'the [private] plan'])
        self.assertEqual(hits(b), ['see [private]-notes', 'the [private] plan'], 'the allow line reached another repository')
        wt = os.path.join(self.box, 'wt')
        self.git(a, 'worktree', 'add', '-q', wt, '-b', 'side')
        self.assertEqual(own_words_path(wt), own, 'a worktree has a list of its own')
        os.remove(self.words_file)
        del os.environ['TELONION_WORDS']            # no main list was selected
        self.assertEqual(read_words(a).paths, [own], 'with no main list, the repository list alone')
        self.assertIsNone(read_words(b))
        self.assertIsNone(own_words_path(os.path.join(self.box, 'no-such-folder')))


class Includes(Box):
    def setUp(self):
        super().setUp()
        self.lists = os.path.join(self.box, 'lists')
        os.makedirs(self.lists)

    def list_file(self, name, text):
        path = os.path.join(self.lists, name)
        with open(path, 'w') as f:
            f.write(text)
        return path

    def test_an_included_file_adds_its_patterns_and_allow_lines(self):
        self.list_file('names.txt', '# written by another tool\nquokka\nallow: quokka-free\n')
        self.words(f'zephyr\ninclude: {os.path.join(self.lists, "names.txt")}\n')
        r = self.repo()
        self.commit(r, {'n.txt': 'a quokka here\nthis is quokka-free\nthe zephyr plan\n'})
        words = read_words(r)
        self.assertEqual((len(words.words), len(words.allows), words.included), (2, 1, (1, 1, 1)))
        self.assertEqual(sorted(x for _, x in read_push(r, ['HEAD'], [], words)['private']),
                         ['a [private] here', 'the [private] plan'])

    def test_a_path_from_home_or_from_the_folder_of_the_list_that_names_it(self):
        self.list_file('a.txt', 'quokka\ninclude: b.txt\n')
        self.list_file('b.txt', 'wombat\n')
        self.words('include: ~/lists/a.txt\nINCLUDE: lists/b.txt\n')
        w = Words.read(self.words_file)
        self.assertEqual((len(w.words), w.included), (2, (2, 2, 0)), 'a file named twice is read once')

    def test_an_include_that_leads_back_to_the_list_ends_there(self):
        self.list_file('a.txt', f'quokka\ninclude: {self.words_file}\n')
        self.words('zephyr\ninclude: ~/lists/a.txt\n')
        w = Words.read(self.words_file)
        self.assertEqual((len(w.words), w.included), (2, (1, 1, 0)))

    def test_an_include_that_is_missing_or_cannot_be_read_stops_the_reading(self):
        hidden = os.path.join(self.box, 'quokka-folder', 'names.txt')
        for line, says in ((f'include: {hidden}', 'the file it includes is not there'),
                           (f'include: {self.lists}', 'the file it includes could not be read'),
                           ('include:', 'an include that names no file')):
            self.words(f'zephyr\n{line}\n')
            with self.assertRaises(OSError) as e:
                Words.read(self.words_file)
            self.assertEqual(str(e.exception).split(' (')[0], f'~/words.txt line 2: {says}')
        if os.geteuid():                           # root reads a file whatever its mode
            locked = self.list_file('locked.txt', 'quokka\n')
            os.chmod(locked, 0)
            self.words(f'include: {locked}\n')
            with self.assertRaises(OSError):
                Words.read(self.words_file)

    def test_an_include_inside_an_included_file_names_its_place(self):
        self.list_file('a.txt', 'quokka\n\ninclude: missing.txt\n')
        self.words('zephyr\ninclude: ~/lists/a.txt\n')
        with self.assertRaises(OSError) as e:
            Words.read(self.words_file)
        self.assertEqual(str(e.exception),
                         '~/words.txt line 2, line 3 of the file it includes: the file it includes is not there')

    def test_a_repositorys_own_list_includes_for_itself_alone(self):
        self.words('zephyr\n')
        names = self.list_file('names.txt', 'quokka\n')
        a, b = self.repo('a'), self.repo('b')
        for r in (a, b):
            self.commit(r, {'n.txt': 'a quokka here\n'})
        with open(own_words_path(a), 'w') as f:
            f.write(f'include: {names}\n')
        hits = lambda r: [x for _, x in read_push(r, ['HEAD'], [], read_words(r))['private']]
        self.assertEqual((hits(a), hits(b)), (['a [private] here'], []))
        self.assertEqual(read_words(a).included, (1, 1, 0))


class NextCommit(Box):
    def setUp(self):
        super().setUp()
        self.words('zephyr\nproject-x\n')
        self.r = self.repo()

    def read(self, **kw):
        return read_commit(self.r, Words.read(self.words_file), **kw)

    def test_before_the_first_commit_everything_staged_is_read(self):
        self.stage(self.r, {'a.txt': 'the zephyr notes\n', 'project-x.md': 'fine\n'})
        r = self.read()
        self.assertEqual(sorted(r['private']), [('a.txt:1', 'the [private] notes'), ('new file', '[private].md')])
        self.assertEqual((r['lines'], r['files']), (2, 2))

    def test_carriage_returns_in_added_text_preserve_git_line_numbers(self):
        self.words('zephyr\n^end row$\n')
        self.stage(self.r, {'table.txt': 'first field\rzephyr\nend row\r\nnext zephyr'})
        staged = self.read()
        self.git(self.r, 'commit', '-qm', 'Table rows')
        pushed = read_push(self.r, ['HEAD'], words=read_words(self.r))
        for result, prefix in ((staged, ''), (pushed, self.head(self.r)[:7] + ' ')):
            with self.subTest(prefix=prefix):
                self.assertEqual((result['lines'], result['files']), (3, 1))
                self.assertEqual(result['private'], [(prefix + 'table.txt:1', r'first field\r[private]'),
                                                     (prefix + 'table.txt:2', '[private]'),
                                                     (prefix + 'table.txt:3', 'next [private]')])

    def test_only_what_the_commit_adds(self):
        self.commit(self.r, {'a.txt': 'an old zephyr line\n'})
        with open(os.path.join(self.r, 'a.txt'), 'a') as f:
            f.write('a new line\n')
        self.git(self.r, 'add', 'a.txt')
        with open(os.path.join(self.r, 'a.txt'), 'a') as f:
            f.write('zephyr, changed but not staged\n')
        r = self.read()
        self.assertEqual((r['private'], r['lines'], r['files']), ([], 1, 0))

    def test_a_rename_to_a_name_that_holds_a_word(self):
        self.commit(self.r, {'plain.md': 'a\n'})
        self.git(self.r, 'mv', 'plain.md', 'project-x.md')
        self.assertEqual(self.read()['private'], [('new file', '[private].md')])

    def test_edited_renames_report_only_added_destination_lines(self):
        original = ''.join(f'Map sheet {n}\n' for n in range(12))
        legend = ''.join(f'Legend entry {n}\n' for n in range(12))
        base = self.commit(self.r, {'.gitattributes': '*.drawing -diff\n', 'map.drawing': original,
                                    'symbols.txt': legend})
        self.git(self.r, 'mv', 'map.drawing', 'map notes.txt')
        self.git(self.r, 'mv', 'symbols.txt', 'legend.txt')
        self.stage(self.r, {'map notes.txt': original + 'North arrow\n', 'legend.txt': legend + 'Scale bar\n'})

        self.words('North arrow\nScale bar\nMap sheet\nLegend entry\n')
        staged = self.read()
        self.git(self.r, 'commit', '-qm', 'Map notes')
        tip = self.head(self.r)
        pushed = read_push(self.r, [tip], [base], read_words(self.r))
        for result, prefix in ((staged, ''), (pushed, tip[:7] + ' ')):
            with self.subTest(prefix=prefix):
                self.assertEqual((result['lines'], result['files']), (2, 2))
                self.assertEqual(sorted(result['private']), [(prefix + 'legend.txt:13', '[private]'),
                                                            (prefix + 'map notes.txt:13', '[private]')])
        self.assertEqual(pushed['opaque'], [])

    def test_edited_rename_into_a_binary_path_keeps_its_file_approval(self):
        original = ''.join(f'Map sheet {n}\n' for n in range(12))
        base = self.commit(self.r, {'.gitattributes': '*.drawing -diff\n', 'map.txt': original, 'key': 'East\n'})
        self.git(self.r, 'mv', 'map.txt', 'map.drawing')
        self.git(self.r, 'mv', 'key', 'legend')
        self.stage(self.r, {'map.drawing': original + 'North arrow\n'})
        self.words('North arrow\n')
        staged = self.read()
        self.git(self.r, 'commit', '-qm', 'Map drawing')
        tip = self.head(self.r)
        pushed = read_push(self.r, [tip], [base], read_words(self.r))
        for result, prefix in ((staged, ''), (pushed, tip[:7] + ' ')):
            with self.subTest(prefix=prefix):
                self.assertEqual((result['lines'], result['files']), (0, 2))
                self.assertEqual(result['private'], [(prefix + 'map.drawing:13', '[private]')])
        self.assertEqual([(path, sha, kind) for path, _, sha, kind in pushed['opaque']], [('map.drawing', tip, 'file')])

    def test_edited_merge_rename_compares_each_parent_blob(self):
        lines = [f'Map sheet {n}\n' for n in range(15)]
        self.commit(self.r, {'.gitattributes': '*.drawing -diff\n', 'map.drawing': ''.join(lines)})
        self.git(self.r, 'checkout', '-qb', 'side')
        side = self.commit(self.r, {'map.drawing': ''.join(['North border\n'] + lines[1:])})
        self.git(self.r, 'checkout', '-q', 'main')
        main = self.commit(self.r, {'map.drawing': ''.join(lines[:-1] + ['South border\n'])})
        self.git(self.r, 'merge', '--no-ff', '--no-commit', 'side')
        self.git(self.r, 'mv', 'map.drawing', 'map.txt')
        self.git(self.r, 'commit', '-qm', 'Map borders')
        tip = self.head(self.r)
        self.words('North border\nSouth border\n')
        result = read_push(self.r, [tip], [main, side], read_words(self.r))
        self.assertEqual((result['lines'], result['files'], result['opaque']), (2, 1, []))
        self.assertEqual(sorted(result['private']), [(tip[:7] + ' map.txt:1', '[private]'),
                                                     (tip[:7] + ' map.txt:15', '[private]')])

    def test_credentials_and_files_that_hold_keys(self):
        self.stage(self.r, {'conf.py': f'TOKEN = "{TOKEN}"\n', '.env': 'x\n'})
        hits = self.read()['credentials']
        self.assertEqual(sorted(what for _, what, _ in hits), ['a GitHub token', 'a file that holds keys by its name'])
        self.assertFalse(any(TOKEN in w + x for w, _, x in hits), 'a token was shown')

    def test_the_message_and_who_the_commit_is_by(self):
        self.stage(self.r, {'a.txt': 'fine\n'})
        self.assertEqual(self.read(staged=False, message='notes for zephyr\n\nmore\n')['private'],
                         [('commit message', 'notes for [private]')])
        self.git(self.r, 'config', 'user.name', 'Zephyr Sample')
        self.assertEqual(sorted(w for w, _ in self.read()['private']), ['author', 'committer'])

    def test_a_failing_git_command_is_never_clean(self):
        os.makedirs(os.path.join(self.box, 'not-a-repo'))
        with self.assertRaises(GitError):
            read_commit(os.path.join(self.box, 'not-a-repo'), Words.read(self.words_file))


class Credentials(Box):
    def setUp(self):
        super().setUp()
        self.r, self.origin = self.repo(), self.bare()
        self.commit(self.r, {'a.txt': 'plain text, a password field named in prose, sk-short\n', '.env.example': 'KEY=\n'})

    def read(self, **kw):
        return read_push(self.r, ['HEAD'], fetched(self.r, 'origin'), None, **kw)

    def again(self, files, message='c'):
        """`files` in a new commit on the remote's tip, as the only change the push would send."""
        self.git(self.r, 'reset', '-q', '--hard', 'origin/main')
        self.commit(self.r, files, message)
        return self.read()

    def test_plain_text_and_an_example_env_file(self):
        r = self.read()
        self.assertEqual((r['credentials'], r['code'], r['commits']), ([], [], 1))

    def test_what_is_caught(self):
        self.git(self.r, 'remote', 'add', 'origin', self.origin)
        self.git(self.r, 'push', '-q', 'origin', 'main')
        hits = self.again({'conf.py': f'TOKEN = "{TOKEN}"\n'})['credentials']
        self.assertTrue(any('conf.py:1' in w and what == 'a GitHub token' for w, what, _ in hits), hits)
        self.assertFalse(any(TOKEN in w + x for w, _, x in hits), 'a token was shown')
        hits = self.again({'notes.md': '-----BEGIN ' + 'OPENSSH PRIVATE KEY-----\nabc\n'})['credentials']
        self.assertTrue(any('notes.md' in w and what == 'a private key' for w, what, _ in hits), hits)
        hits = self.again({'keys/id_ed25519': 'x\n', '.env': 'x\n', 'cert.pem': 'x\n'})['credentials']
        names = [x for _, what, x in hits if what == 'a file that holds keys by its name']
        self.assertEqual(sorted(names), ['.env', 'cert.pem', 'keys/id_ed25519'])
        hits = self.again({'b.txt': 'nothing\n'}, f'key {TOKEN}')['credentials']
        self.assertTrue(any(w.startswith('commit ') for w, _, _ in hits), 'a token in a commit message')
        hits = self.again({'c.py': 'API_KEY' + ' = "abcdefgh12345678"\n'})['credentials']   # joined here, so this file holds none
        self.assertEqual([what for _, what, _ in hits], ['a literal given to a secret name'])

    def test_common_secret_assignment_forms(self):
        value = 'made-up-value-1234'
        for text in (
                f'client_secret = "{value}"', f'DB_PASSWORD = "{value}"',
                f'AWS_SECRET_ACCESS_KEY = "{value}"', f'clientSecret = "{value}"',
                f'{{"password": "{value}"}}', f'token={value}', f'export API_KEY={value}'):
            with self.subTest(text=text):
                self.assertEqual(credential_spans(text)[0], 'a literal given to a secret name')
        for text in (f'secretive = "{value}"', f'tokenizer = "{value}"', f'monkey = "{value}"',
                     'password = "short"', 'token = ' + 'TOKEN.encode("ascii")',
                     'secret_at = ' + 'rng.choice(points)'):
            with self.subTest(text=text):
                self.assertIsNone(credential_spans(text)[0])

    def test_a_placeholder_is_not_a_literal(self):
        for text in ('print(f"peer-token: {peers.TOKEN_FILE} (written, mode 0600)")',
                     'auth_token: ${config.access_token_value}', 'API_KEY={settings.api_key_value}',
                     'url = f"https://example.test/?token={session.token_value}"'):
            with self.subTest(text=text):
                self.assertIsNone(credential_spans(text)[0])
        value = 'made-up-' + 'value-1234'
        for text in ('{token: ' + value + '}', 'token: ' + value + '}', 'API_KEY=' + value + '{x}'):
            with self.subTest(text=text):
                self.assertEqual(credential_spans(text)[0], 'a literal given to a secret name')

    def test_long_shell_option_assignments_are_checked_and_masked(self):
        self.words('quokka\n')
        value = 'made-up-' + 'value-1234'
        commands = [(f'tool --password="{value}" quokka', 'tool [credential] [private]'),
                    (f"tool --db-password='{value}'", 'tool [credential]'),
                    (f'tool --api-token={value}', 'tool [credential]'),
                    (f'tool "--password={value}"', 'tool "[credential]"')]
        lines = [line for line, _ in commands] + [f'tool --profile={value}']
        self.stage(self.r, {'run.sh': '\n'.join(lines) + '\n'})
        self.git(self.r, 'commit', '-qm', 'Command options')
        result = read_push(self.r, ['HEAD'], words=read_words(self.r))
        self.assertEqual([excerpt for _, _, excerpt in result['credentials']], [expected for _, expected in commands])
        self.assertEqual([excerpt for _, excerpt in result['private']], ['tool [credential] [private]'])
        self.assertNotIn(value, repr(result))

    def test_variable_references_and_versioned_file_paths_are_not_credentials(self):
        references = ('"${EXAMPLE_PASSWORD}"', "'{settings.password_value}'", '$EXAMPLE_PASSWORD',
                      '"$EXAMPLE_PASSWORD_2"', '{quote}{literal}{quote}', '"${FIRST}${SECOND}"')
        paths = ('/etc/example/v2/token.conf', '../config/v2/token', '~/.config/v2/key.json',
                 'config/v2/token.txt', r'C:\config\v2\token.conf', '/etc/v2/{filename}')
        for text in ([f'password = {ref}' for ref in references]
                     + [f'--api-token="{path}"' for path in paths] + [f'client_secret={paths[0]}']):
            with self.subTest(text=text):
                self.assertEqual(credential_spans(text), (None, []))

        value = 'made-up-' + 'value-1234'
        for literal in (value, value + '/more', '${EXAMPLE_PASSWORD:-' + value + '}', '$EXAMPLE_PASSWORD-' + value,
                        '{first}{second}' + value):
            for quote in ('', '"'):
                with self.subTest(literal=literal, quote=quote):
                    text = f'password={quote}{literal}{quote}'
                    self.assertEqual(credential_spans(text)[1], [(0, len(text))])
        assignment = 'password:' + value
        for suffix in ('}', '}(item)'):
            self.assertEqual(credential_spans('settings={' + assignment + suffix)[1], [(10, 10 + len(assignment))])
        opaque = '/' + 'A1b2C3d4' * 4
        self.assertTrue(credential_spans('api_key=' + opaque)[1])
        what, spans = credential_spans(f'--api-token="/etc/v2/{TOKEN}"')
        self.assertEqual(what, 'a GitHub token')
        self.assertTrue(spans)

    def test_a_token_key_or_secret_literal_holds_a_digit(self):
        for text in ('tokenHeader = "X-Extension-Token"', '"token": "/tmp/example.token",',
                     'let token = e.token.isEmpty ? nil : e.token', "manifest(token_header='Authorization')",
                     '{"token": "example.token"}', 'manifest(token=token_path)', "{'x-api-key': 'the-clients-own'}"):
            with self.subTest(text=text):
                self.assertIsNone(credential_spans(text)[0])
        value = 'made-up-' + 'value-1234'
        for text in ('token = "' + value + '"', 'client' + '_secret: ' + value, 'pass' + 'word = "correct-horse-battery"',
                     'DB' + 'PASSWD=' + 'correcthorsebattery'):
            with self.subTest(text=text):
                self.assertEqual(credential_spans(text)[0], 'a literal given to a secret name')

    def test_an_unquoted_secret_added_to_an_existing_key_file(self):
        self.git(self.r, 'remote', 'add', 'origin', self.origin)
        self.git(self.r, 'push', '-q', 'origin', 'main')
        self.commit(self.r, {'.env': 'PUBLIC=yes\n'})
        self.git(self.r, 'push', '-q', 'origin', 'main')
        value = 'made-up-' + 'value-1234'
        self.commit(self.r, {'.env': 'PUBLIC=yes\nCLIENT_SECRET=' + value + '\n'})
        self.assertIn('a literal given to a secret name', [what for _, what, _ in self.read()['credentials']])

    def test_new_files_that_run_code(self):
        self.git(self.r, 'remote', 'add', 'origin', self.origin)
        self.git(self.r, 'push', '-q', 'origin', 'main')
        self.assertEqual([x for _, x in self.again({'.github/workflows/ci.yml': 'on: push\n'})['code']],
                         ['.github/workflows/ci.yml'])
        self.assertEqual(self.read(allow_code=['.github/workflows/*'])['code'], [], 'a path the repository allows')
        self.assertEqual([x for _, x in self.again({'package.json': '{}\n'})['code']], ['package.json'])


if __name__ == '__main__':
    unittest.main()
