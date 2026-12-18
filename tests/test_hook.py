"""git's hooks: the checks on every push, what the remote holds asked at push time, and the rewrite rule; the checks
on every commit; then the hooks' place in a repository."""
import os
import shutil
import subprocess
import unittest
from unittest.mock import patch

from _helpers import TOKEN, Box
from telonion import hook
from telonion.scan import ZERO


class PrePush(Box):
    def setUp(self):
        super().setUp()
        self.words('zephyr\n')
        self.r, self.origin = self.repo(), self.bare()
        self.base = self.commit(self.r, {'a.txt': 'start\n'}, 'start')
        self.git(self.r, 'remote', 'add', 'origin', self.origin)
        self.git(self.r, 'push', '-q', 'origin', 'main')

    def push(self, lsha, rsha, lref='refs/heads/main', rref=None):
        code, lines = hook.prepush(['origin', self.origin], f'{lref} {lsha} {rref or lref} {rsha}\n', repo=self.r)
        return code, '\n'.join(lines)

    def test_a_clean_push_goes(self):
        code, out = self.push(self.commit(self.r, {'c.txt': 'fine\n'}), self.base)
        self.assertEqual(code, 0, out)
        self.assertIn('1 commit, 1 added line, and 1 new file name read for origin: no private-word or credential matches', out)

    def test_a_private_word_stops_it_and_is_not_shown(self):
        code, out = self.push(self.commit(self.r, {'d.txt': 'the zephyr notes\n'}), self.base)
        self.assertEqual(code, 1, out)
        self.assertIn('the [private] notes', out)
        self.assertNotIn('zephyr', out)

    def test_a_credential_stops_it_and_is_not_shown(self):
        code, out = self.push(self.commit(self.r, {'e.txt': f'{TOKEN}\n'}), self.base)
        self.assertEqual(code, 1, out)
        self.assertIn('a GitHub token', out)
        self.assertNotIn(TOKEN, out)

    def test_rewrites_and_deletions(self):
        pushed = self.commit(self.r, {'f.txt': 'x\n'})
        self.git(self.r, 'push', '-q', 'origin', 'main')
        self.git(self.r, 'reset', '-q', '--hard', 'HEAD~1')
        other = self.commit(self.r, {'g.txt': 'y\n'})
        code, out = self.push(other, pushed)
        self.assertEqual(code, 1, out)
        self.assertIn('force push', out)
        os.environ['TELONION_ALLOW_REWRITE'] = '1'
        self.assertEqual(self.push(other, pushed)[0], 0, 'one rewrite on purpose')
        del os.environ['TELONION_ALLOW_REWRITE']
        self.git(self.r, 'config', 'telonion.allowRewrite', 'true')
        self.assertEqual(self.push(other, pushed)[0], 0, 'the rule turned off for this repository')
        self.git(self.r, 'config', '--unset', 'telonion.allowRewrite')
        code, out = self.push(other, 'ab' * 20)
        self.assertEqual(code, 1, out)
        self.assertIn('fetch and look at it first', out)
        code, out = hook.prepush(['origin', self.origin], f'(delete) {ZERO} refs/heads/main {pushed}\n', repo=self.r)
        self.assertEqual(code, 1, '\n'.join(out))

    def test_a_remote_made_again_empty_is_read_as_empty(self):
        # A word reached the remote once, by a push with no hook. The remote is then made again, empty, while this
        # checkout's remote-tracking ref still names the old commit: the hook asks the remote, so it reads them all.
        self.commit(self.r, {'old.txt': 'the zephyr notes\n'})
        self.git(self.r, 'push', '-q', 'origin', 'main')
        shutil.rmtree(self.origin)
        self.bare()
        tip = self.commit(self.r, {'new.txt': 'fine\n'})
        self.assertTrue(self.head(self.r, 'origin/main'), 'the checkout still remembers the old remote')
        code, out = self.push(tip, ZERO)
        self.assertEqual(code, 1, out)
        self.assertIn('old.txt:1', out)

    def test_ref_names_and_tags_pushed_by_name(self):
        code, out = self.push(self.base, ZERO, 'refs/heads/zephyr-plans')
        self.assertEqual(code, 1, out)
        self.assertNotIn('zephyr', out)
        self.git(self.r, 'tag', '-a', 'v1', '-m', 'the zephyr release')
        code, out = self.push(self.head(self.r, 'refs/tags/v1'), ZERO, 'refs/tags/v1')
        self.assertEqual(code, 1, out)
        self.assertIn('tag v1: the [private] release', out)

    def test_no_word_list_is_said(self):
        os.remove(self.words_file)
        del os.environ['TELONION_WORDS']
        code, out = self.push(self.commit(self.r, {'h.txt': 'zephyr\n'}), self.base)
        self.assertEqual(code, 0, out)
        self.assertIn('credentials were checked, private words were not', out)

    def own_hook(self, code):
        """A pre-push hook of the repository's own: it writes what it was given to a log, then exits with `code`."""
        path, log = os.path.join(self.box, 'own-hook'), os.path.join(self.box, 'own-hook.log')
        with open(path, 'w') as f:
            f.write(f'#!/bin/sh\n{{ echo "args: $*"; cat; }} > "{log}"\nexit {code}\n')
        os.chmod(path, 0o755)
        return path, log

    def test_the_repositorys_own_check_runs_first_with_what_git_gave(self):
        own, log = self.own_hook(0)
        tip = self.commit(self.r, {'c.txt': 'fine\n'})
        refs = f'refs/heads/main {tip} refs/heads/main {self.base}\n'
        code, lines = hook.prepush(['origin', self.origin], refs, repo=self.r, first=own)
        self.assertEqual(code, 0, lines)
        self.assertEqual(self.read(log), f'args: origin {self.origin}\n{refs}')
        self.assertIn('ran first and passed', '\n'.join(lines))

    def test_when_the_repositorys_own_check_stops_it_nothing_is_read(self):
        own, _ = self.own_hook(3)
        tip = self.commit(self.r, {'d.txt': 'the zephyr notes\n'})
        code, lines = hook.prepush(['origin', self.origin], f'refs/heads/main {tip} refs/heads/main {self.base}\n',
                                   repo=self.r, first=own)
        self.assertEqual(code, 3, lines)
        self.assertIn('did not read it', '\n'.join(lines))

    def test_a_hook_file_that_is_not_executable_is_skipped_as_git_skips_it(self):
        own, log = self.own_hook(1)
        os.chmod(own, 0o644)
        tip = self.commit(self.r, {'e.txt': 'fine\n'})
        code, lines = hook.prepush(['origin', self.origin], f'refs/heads/main {tip} refs/heads/main {self.base}\n',
                                   repo=self.r, first=own)
        self.assertEqual(code, 0, lines)
        self.assertFalse(os.path.exists(log))

    def test_a_list_that_cannot_be_read_stops_it(self):
        os.remove(self.words_file)
        os.makedirs(self.words_file)
        code, out = self.push(self.commit(self.r, {'h.txt': 'fine\n'}), self.base)
        self.assertEqual(code, 1, out)
        self.assertIn('could not be read', out)

    def test_an_include_that_is_missing_stops_it_and_its_path_is_not_shown(self):
        self.words(f'zephyr\ninclude: {os.path.join(self.box, "quokka", "names.txt")}\n')
        code, out = self.push(self.commit(self.r, {'h.txt': 'fine\n'}), self.base)
        self.assertEqual(code, 1, out)
        self.assertIn('main word list line 2: the file it includes is not there', out)
        self.assertNotIn('quokka', out)


class Commit(Box):
    def setUp(self):
        super().setUp()
        self.words('zephyr\n')
        self.r = self.repo()
        self.commit(self.r, {'a.txt': 'start\n'}, 'start')

    def pre_commit(self, first=None):
        code, lines = hook.commit_hook('pre-commit', [], repo=self.r, first=first)
        return code, '\n'.join(lines)

    def commit_msg(self, text, first=None):
        path = os.path.join(self.r, '.git', 'COMMIT_EDITMSG')
        with open(path, 'w') as f:
            f.write(text)
        code, lines = hook.commit_hook('commit-msg', [path], repo=self.r, first=first)
        return code, '\n'.join(lines)

    def test_a_clean_commit_goes(self):
        self.stage(self.r, {'b.txt': 'fine\n'})
        code, out = self.pre_commit()
        self.assertEqual(code, 0, out)
        self.assertIn('1 added line and 1 new file name read for the commit: nothing private and no credentials', out)

    def test_a_private_word_stops_it_and_is_not_shown(self):
        self.stage(self.r, {'b.txt': 'the zephyr notes\n', 'zephyr.md': 'x\n'})
        code, out = self.pre_commit()
        self.assertEqual(code, 1, out)
        self.assertIn('private word: b.txt:1: the [private] notes', out)
        self.assertIn('private word: new file: [private].md', out)
        self.assertNotIn('zephyr', out)

    def test_a_credential_stops_it_and_is_not_shown(self):
        self.stage(self.r, {'e.txt': f'{TOKEN}\n'})
        code, out = self.pre_commit()
        self.assertEqual(code, 1, out)
        self.assertIn('credential (a GitHub token): e.txt:1: [credential]', out)
        self.assertNotIn(TOKEN, out)

    def test_a_new_file_that_runs_code_waits_for_the_push(self):
        self.stage(self.r, {'.github/workflows/ci.yml': 'on: push\n'})
        self.assertEqual(self.pre_commit()[0], 0)

    def test_the_entire_message_draft_is_checked(self):
        self.git(self.r, 'config', 'telonion.holdCredits', 'true')
        message = ('Subject\n# zephyr in a comment\n# ------------------------ >8 ------------------------\n'
                   f'{TOKEN}\nAssisted-by: Test fixture\n')
        for editor in (':', 'editor'):
            with self.subTest(editor=editor):
                os.environ['GIT_EDITOR'] = editor
                code, out = self.commit_msg(message)
                self.assertEqual(code, 1, out)
                self.assertIn('# [private] in a comment', out)
                self.assertIn('credential (a GitHub token): commit message: [credential]', out)
                self.assertIn('commit message line 5: an Assisted-by line', out)
                self.assertNotIn('zephyr', out)
                self.assertNotIn(TOKEN, out)

    def test_the_commit_check_turned_off_in_a_repository(self):
        self.git(self.r, 'config', 'telonion.checkCommits', 'false')
        self.stage(self.r, {'b.txt': 'the zephyr notes\n'})
        code, out = self.pre_commit()
        self.assertEqual(code, 0, out)
        self.assertIn('the commit check is off in this repository', out)
        self.assertEqual(self.commit_msg('zephyr\n')[0], 0)

    def own_hook(self, code):
        """A hook of the repository's own: it writes its arguments to a log, then exits with `code`."""
        path, log = os.path.join(self.box, 'own-hook'), os.path.join(self.box, 'own-hook.log')
        with open(path, 'w') as f:
            f.write(f'#!/bin/sh\necho "args: $*" >> "{log}"\nexit {code}\n')
        os.chmod(path, 0o755)
        return path, log

    def test_the_repositorys_own_check_runs_first(self):
        own, log = self.own_hook(0)
        self.stage(self.r, {'b.txt': 'fine\n'})
        code, out = self.pre_commit(first=own)
        self.assertEqual(code, 0, out)
        self.assertIn("this repository's own pre-commit check ran first and passed (pre-commit.chained)", out)
        code, out = self.commit_msg('fine\n', first=own)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.read(log), f"args: \nargs: {os.path.join(self.r, '.git', 'COMMIT_EDITMSG')}\n")
        own, _ = self.own_hook(3)
        self.stage(self.r, {'c.txt': 'the zephyr notes\n'})
        code, out = self.pre_commit(first=own)
        self.assertEqual(code, 3, out)
        self.assertIn('stopped the commit, so Telonion did not read it', out)

    def test_a_list_that_cannot_be_read_stops_it(self):
        os.remove(self.words_file)
        os.makedirs(self.words_file)
        self.stage(self.r, {'b.txt': 'fine\n'})
        code, out = self.pre_commit()
        self.assertEqual(code, 1, out)
        self.assertIn('could not be read', out)

    def test_a_message_that_cannot_be_read_stops_it(self):
        code, lines = hook.commit_hook('commit-msg', [os.path.join(self.box, 'no-such-file')], repo=self.r)
        self.assertEqual(code, 1, lines)
        self.assertEqual(hook.commit_hook('commit-msg', [], repo=self.r)[0], 1, 'no message file named')


class Install(Box):
    def test_the_hook_on_real_pushes(self):
        self.words('zephyr\n')
        r, origin = self.repo(), self.bare()
        self.commit(r, {'a.txt': 'start\n'})
        self.git(r, 'remote', 'add', 'origin', origin)
        done, words = hook.install(r)
        path = os.path.join(r, '.git', 'hooks', 'pre-push')
        self.assertTrue(done and 'written' in words, words)
        self.assertTrue(os.access(path, os.X_OK) and hook.MARK in self.read(path))
        self.assertIn('in place', hook.install(r)[1])
        self.commit(r, {'b.txt': f'{TOKEN}\n'})
        p = subprocess.run(['git', '-C', r, 'push', '-q', 'origin', 'main'], capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0, p.stderr)
        self.assertIn('stopped', p.stderr)
        self.assertNotIn(TOKEN, p.stderr)
        landed = subprocess.run(['git', '--git-dir', origin, 'rev-parse', '-q', '--verify', 'refs/heads/main'],
                                capture_output=True, text=True).stdout.strip()
        self.assertEqual(landed, '', 'something reached the remote')
        self.git(r, 'reset', '-q', '--hard', 'HEAD~1')
        p = subprocess.run(['git', '-C', r, 'push', '-q', 'origin', 'main'], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('Telonion: 1 commit', p.stderr)

    def test_the_hooks_on_real_commits(self):
        self.words('zephyr\n')
        r = self.repo()
        self.commit(r, {'a.txt': 'start\n'})
        done, words = hook.install(r)
        self.assertTrue(done and 'pre-push, pre-commit, and commit-msg hooks written' in words, words)
        for name in hook.HOOKS:
            path = os.path.join(r, '.git', 'hooks', name)
            self.assertTrue(os.access(path, os.X_OK) and hook.mark(name) in self.read(path), name)
        start = self.head(r)

        def commit(*args):
            return subprocess.run(['git', '-C', r, 'commit', '-q', *args], capture_output=True, text=True)

        self.stage(r, {'b.txt': 'the zephyr notes\n'})
        p = commit('-m', 'notes')
        self.assertNotEqual(p.returncode, 0, p.stderr)
        self.assertIn('Telonion: the commit is stopped', p.stderr)
        self.assertNotIn('zephyr', p.stderr)
        self.assertEqual(self.head(r), start, 'the commit was made')
        with open(os.path.join(r, 'a.txt'), 'a') as f:
            f.write('fine\n')
        p = commit('-m', 'only a.txt', 'a.txt')    # git builds an index of its own: the staged b.txt is not in it
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('Telonion: 1 added line and 0 new file names read for the commit', p.stderr)
        self.assertIn('Telonion: the commit message read', p.stderr)
        self.git(r, 'rm', '-q', '-f', 'b.txt')
        with open(os.path.join(r, 'a.txt'), 'a') as f:
            f.write('zephyr, not staged\n')
        p = commit('-a', '-m', 'all')              # -a stages it: it is read
        self.assertNotEqual(p.returncode, 0, p.stderr)
        self.assertIn('private word: a.txt:3', p.stderr)
        self.git(r, 'checkout', '--', 'a.txt')
        self.stage(r, {'c.txt': 'fine\n'})
        p = commit('-m', 'zephyr in the message')
        self.assertNotEqual(p.returncode, 0, p.stderr)
        self.assertIn('private word: commit message: [private] in the message', p.stderr)
        self.assertEqual(commit('-m', 'fine').returncode, 0)

    def write(self, path, text):
        with open(path, 'w') as f:
            f.write(text)
        os.chmod(path, 0o755)

    def push(self, repo):
        return subprocess.run(['git', '-C', repo, 'push', '-q', 'origin', 'main'], capture_output=True, text=True)

    def test_explicit_cleanup_modes_keep_text_below_scissors_on_real_commits(self):
        self.words('zephyr\n')
        editor = os.path.join(self.box, 'editor')
        self.write(editor, '#!/bin/sh\nprintf "edited\\n" >> "$1"\n')
        for mode in ('verbatim', 'whitespace', 'strip'):
            with self.subTest(mode=mode):
                r = self.repo('cleanup-' + mode)
                self.git(r, 'config', 'commit.cleanup', mode)
                self.assertTrue(hook.install(r)[0])
                self.stage(r, {'clean.txt': 'clean\n'})
                message = os.path.join(r, 'message')
                with open(message, 'w') as f:
                    f.write('subject\n# ------------------------ >8 ------------------------\nzephyr stays in the message\n')
                p = subprocess.run(['git', '-C', r, 'commit', '-q', '-t', message],
                                   env=dict(os.environ, GIT_EDITOR=editor), capture_output=True, text=True)
                self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn('private word: commit message: [private] stays in the message', p.stderr)
                self.assertNotIn('zephyr', p.stderr)

    def test_hook_checks_text_git_can_keep_under_cleanup_overrides(self):
        self.words('zephyr\n')
        plain, guarded = self.repo('plain'), self.repo('guarded')
        self.assertTrue(hook.install(guarded)[0])
        editor = os.path.join(self.box, 'editor')
        self.write(editor, '#!/bin/sh\nexit 0\n')
        cut = '# ------------------------ >8 ------------------------\n'
        for mode, args, line in (('default', ['--edit'], 'zephyr footer'),
                                 ('scissors', [], 'zephyr footer'),
                                 ('scissors', ['--edit', '--cleanup=verbatim'], 'zephyr footer'),
                                 ('strip', ['--cleanup=verbatim'], '# zephyr heading')):
            with self.subTest(mode=mode, args=args):
                for repo in (plain, guarded):
                    self.git(repo, 'config', 'commit.cleanup', mode)
                    p = subprocess.run(['git', '-C', repo, 'commit', '--allow-empty', '-q', *args, '-m',
                                        'Notes\n\n' + cut + line], capture_output=True, text=True,
                                       env=dict(os.environ, GIT_EDITOR=editor))
                    if repo == plain:
                        self.assertEqual(p.returncode, 0, p.stderr)
                        self.assertIn(line, self.git(repo, 'log', '-1', '--format=%B'))
                    else:
                        self.assertNotEqual(p.returncode, 0, p.stderr)
                        self.assertIn('[private]', p.stderr)
                        self.assertNotIn('zephyr', p.stderr)

    def test_the_repositorys_own_hook_is_kept_and_runs_first(self):
        self.words('zephyr\n')
        r, origin = self.repo(), self.bare()
        self.commit(r, {'a.txt': 'start\n'})
        self.git(r, 'remote', 'add', 'origin', origin)
        path, chained = (os.path.join(r, '.git', 'hooks', name) for name in ('pre-push', hook.CHAINED))
        log = os.path.join(self.box, 'own.log')
        own = f'#!/bin/sh\ncat > /dev/null\necho ran >> "{log}"\nexit 0\n'
        self.write(path, own)
        done, words = hook.install(r)
        self.assertTrue(done and 'runs first' in words, words)
        self.assertEqual(self.read(chained), own)
        self.assertTrue(os.access(chained, os.X_OK))
        self.assertEqual((hook.state(r)['hook'], hook.state(r)['chained']), ('in place', True))
        self.commit(r, {'b.txt': f'{TOKEN}\n'})
        p = self.push(r)
        self.assertNotEqual(p.returncode, 0, p.stderr)
        self.assertIn('stopped', p.stderr)
        self.assertEqual(self.read(log), 'ran\n', 'its own check ran first')
        self.git(r, 'reset', '-q', '--hard', 'HEAD~1')
        p = self.push(r)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('ran first and passed', p.stderr)
        self.assertEqual(self.read(log), 'ran\nran\n')
        self.write(chained, '#!/bin/sh\necho "refused by its own check" >&2\nexit 1\n')
        self.commit(r, {'c.txt': 'fine\n'})
        p = self.push(r)
        self.assertNotEqual(p.returncode, 0, p.stderr)
        self.assertIn('refused by its own check', p.stderr)
        self.assertIn('did not read it', p.stderr)
        done, words = hook.uninstall(r)
        self.assertTrue(done and 'put back' in words, words)
        self.assertFalse(os.path.lexists(chained))
        self.assertIn('refused by its own check', self.read(path))

    def test_the_repositorys_own_commit_hooks_are_kept_and_run_first(self):
        self.words('zephyr\n')
        r = self.repo()
        self.commit(r, {'a.txt': 'start\n'})
        hooks, log = os.path.join(r, '.git', 'hooks'), os.path.join(self.box, 'own.log')
        self.write(os.path.join(hooks, 'pre-commit'), f'#!/bin/sh\necho pre-commit >> "{log}"\n')
        own_msg = f'#!/bin/sh\necho "commit-msg: $(head -n 1 "$1")" >> "{log}"\necho "Seen-by: zephyr" >> "$1"\n'
        self.write(os.path.join(hooks, 'commit-msg'), own_msg)
        done, words = hook.install(r)
        self.assertTrue(done, words)
        self.assertIn("this repository's own pre-commit and commit-msg hooks run first", words)
        self.assertEqual(self.read(os.path.join(hooks, 'commit-msg.chained')), own_msg)
        self.stage(r, {'b.txt': 'fine\n'})
        p = subprocess.run(['git', '-C', r, 'commit', '-q', '-m', 'fine'], capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0, 'the line its own hook added to the message was not read')
        self.assertIn('private word: commit message: Seen-by: [private]', p.stderr)
        self.assertEqual(self.read(log), 'pre-commit\ncommit-msg: fine\n')
        done, words = hook.uninstall(r)
        self.assertTrue(done and 'put back' in words, words)
        self.assertEqual(self.read(os.path.join(hooks, 'commit-msg')), own_msg)
        self.assertEqual(sorted(n for n in os.listdir(hooks) if not n.endswith('.sample')), ['commit-msg', 'pre-commit'])

    def test_the_tool_that_wrote_the_hook_writes_it_again(self):
        r = self.repo()
        path, chained = (os.path.join(r, '.git', 'hooks', name) for name in ('pre-push', hook.CHAINED))
        own = '#!/bin/sh\nexit 0\n'
        self.write(path, own)
        self.assertTrue(hook.install(r)[0])
        self.write(path, own)                      # the same hook, written again in its old place
        done, words = hook.install(r)
        self.assertTrue(done, words)
        self.assertEqual(hook.state(r)['hook'], 'in place')
        self.assertEqual(self.read(chained), own)
        self.write(path, '#!/bin/sh\nexit 2\n')    # a different one: nothing changes until a person keeps one
        done, words = hook.install(r)
        self.assertFalse(done)
        self.assertIn('look at both', words)
        self.assertEqual((self.read(path), self.read(chained)), ('#!/bin/sh\nexit 2\n', own))
        self.assertFalse(hook.uninstall(r)[0], "another tool's hook was taken out")

    def test_required_hook_restoration_can_resume_after_a_config_write_fails(self):
        for retry in ('uninstall', 'install'):
            with self.subTest(retry=retry):
                repo = self.repo(retry)
                path = hook.hook_path(repo)
                original = '#!/bin/sh\nexit 0\n'
                self.write(path, original)
                original_stat = os.lstat(path)
                self.assertTrue(hook.install(repo)[0])
                lock = os.path.join(repo, '.git', 'config.lock')
                with open(lock, 'x'):
                    with self.assertRaises(hook.GitError):
                        hook.uninstall(repo)
                os.unlink(lock)
                self.assertEqual(hook.required_hooks(repo), {'pre-push'})
                if retry == 'install':
                    done, words = hook.install(repo)
                    self.assertTrue(done, words)
                    self.assertEqual(hook.state(repo)['hook'], 'in place')
                    self.assertTrue(os.path.samestat(original_stat, os.lstat(path + '.chained')))
                    self.assertEqual(hook.required_hooks(repo), {'pre-push'})
                done, words = hook.uninstall(repo)
                self.assertTrue(done, words)
                self.assertTrue(os.path.samestat(original_stat, os.lstat(path)))
                self.assertEqual(self.read(path), original)
                self.assertTrue(os.access(path, os.X_OK))
                self.assertEqual(hook.required_hooks(repo), set())
                remaining = [entry for entry in os.listdir(os.path.dirname(path)) if not entry.endswith('.sample')]
                self.assertEqual(remaining, ['pre-push'])

    def test_an_unrelated_active_hook_cannot_account_for_a_missing_required_chain(self):
        repo = self.repo()
        path = hook.hook_path(repo)
        self.write(path, '#!/bin/sh\nexit 0\n')
        self.assertTrue(hook.install(repo)[0])
        os.unlink(path + '.chained')
        self.write(path, '#!/bin/sh\nexit 1\n')
        for operation in (hook.uninstall, hook.install):
            done, words = operation(repo)
            self.assertFalse(done, words)
            self.assertIn('required', words)
            self.assertEqual(hook.required_hooks(repo), {'pre-push'})
            self.assertEqual(self.read(path), '#!/bin/sh\nexit 1\n')

    def test_restoring_a_linked_hook_resumes_after_a_filesystem_error(self):
        for operation in ('replace', 'unlink'):
            with self.subTest(operation=operation):
                repo = self.repo(operation)
                path = hook.hook_path(repo)
                program = os.path.join(repo, 'project-check')
                self.write(program, '#!/bin/sh\nexit 0\n')
                target = os.path.relpath(program, os.path.dirname(path))
                os.symlink(target, path)
                self.assertTrue(hook.install(repo, update=True)[0])
                with patch.object(hook.os, operation, side_effect=OSError('write interrupted')):
                    with self.assertRaises(OSError):
                        hook.uninstall(repo)
                done, words = hook.uninstall(repo)
                self.assertTrue(done, words)
                self.assertEqual(os.readlink(path), target)
                self.assertEqual(hook.required_hooks(repo), set())
                remaining = [entry for entry in os.listdir(os.path.dirname(path)) if not entry.endswith('.sample')]
                self.assertEqual(remaining, ['pre-push'])

    def test_gits_template_gives_the_hook_to_new_repositories(self):
        self.assertEqual(hook.template_state()['hook'], 'none')
        done, words = hook.template_on()
        self.assertTrue(done, words)
        self.assertEqual(self.git(self.box, 'config', '--global', '--get', 'init.templateDir').strip(), hook.own_template())
        made, cloned = os.path.join(self.box, 'made'), os.path.join(self.box, 'cloned')
        subprocess.run(['git', 'init', '-q', made], check=True)
        subprocess.run(['git', 'clone', '-q', made, cloned], check=True, capture_output=True)
        for repo in (made, cloned):
            self.assertEqual({n: h['hook'] for n, h in hook.state(repo)['hooks'].items()},
                             {n: 'in place' for n in hook.HOOKS})
        self.assertTrue(hook.template_on()[0], 'a second time changes nothing')
        done, words = hook.template_off()
        self.assertTrue(done, words)
        self.assertIsNone(hook.template_state()['dir'])
        later = os.path.join(self.box, 'later')
        subprocess.run(['git', 'init', '-q', later], check=True)
        self.assertEqual(hook.state(later)['hook'], 'none')

    def test_a_foreign_hook_in_an_unselected_template_is_preserved(self):
        folder = os.path.join(hook.own_template(), 'hooks')
        os.makedirs(folder)
        path = os.path.join(folder, 'commit-msg')
        original = '#!/bin/sh\nexit 0\n'
        self.write(path, original)
        for update in (True, False):
            with self.subTest(update=update):
                done, words = hook.template_on(update=update)
                self.assertFalse(done, words)
                self.assertIn("another tool's", words)
                self.assertIsNone(hook.template_state()['dir'])
                self.assertEqual(os.listdir(folder), ['commit-msg'])
                self.assertEqual(self.read(path), original)
                self.assertTrue(os.access(path, os.X_OK))

    def test_an_unselected_template_keeps_a_link_to_an_unavailable_hook(self):
        folder = os.path.join(hook.own_template(), 'hooks')
        os.makedirs(folder)
        path = os.path.join(folder, 'pre-push')
        os.symlink('project-check', path)
        done, words = hook.template_on()
        self.assertFalse(done, words)
        self.assertIsNone(hook.template_state()['dir'])
        self.assertEqual(os.readlink(path), 'project-check')
        self.assertEqual(os.listdir(folder), ['pre-push'])

    def test_template_off_reports_an_unset_failure(self):
        self.assertTrue(hook.template_on()[0])
        lock = os.path.join(self.box, 'gitconfig.lock')
        with open(lock, 'w'):
            pass
        done, words = hook.template_off()
        self.assertFalse(done, words)
        self.assertIn('could not be unset', words)
        self.assertEqual(hook.template_state()['dir'], hook.own_template())
        self.assertEqual(hook.template_state()['hook'], 'none')

    def test_worktrees_and_folders_inside_share_the_hook(self):
        r = self.repo()
        self.commit(r, {'a.txt': 'x\n', 'sub/b.txt': 'y\n'})
        wt = os.path.join(self.box, 'wt')
        self.git(r, 'worktree', 'add', '-q', wt, '-b', 'side')
        self.assertTrue(hook.install(wt)[0])
        self.assertEqual(hook.state(r)['path'], os.path.join(r, '.git', 'hooks', 'pre-push'))
        self.assertEqual(hook.state(r)['hook'], 'in place')
        self.assertEqual(hook.state(os.path.join(r, 'sub'))['hook'], 'in place')

    def test_a_hooks_path_is_left_alone(self):
        r = self.repo()
        shared = os.path.join(self.box, 'shared-hooks')
        self.git(r, 'config', 'core.hooksPath', shared)
        done, words = hook.install(r)
        self.assertFalse(done)
        self.assertIn('core.hooksPath', words)
        self.assertFalse(os.path.exists(shared))

    def test_uninstall_in_a_linked_worktree_preserves_shared_hooks_and_the_common_pin(self):
        repo, owner = self.repo('main-repo'), self.repo('shared-repo')
        self.commit(repo, {'a.txt': 'start\n'})
        linked = os.path.join(self.box, 'linked')
        self.git(repo, 'worktree', 'add', '-q', '-b', 'side', linked)
        self.git(repo, 'config', 'extensions.worktreeConfig', 'true')
        self.assertTrue(hook.install(repo, pin=True)[0])
        release = hook.runtime.configured(repo)
        path = hook.hook_path(owner)
        self.write(path, '#!/bin/sh\nexit 0\n')
        self.assertTrue(hook.install(owner)[0])
        wrapper, chain = self.read(path), self.read(path + '.chained')
        for directory in (os.path.dirname(path), os.path.join(self.box, 'unused-hooks')):
            with self.subTest(directory=directory):
                self.git(linked, 'config', '--worktree', 'core.hooksPath', directory)
                done, words = hook.uninstall(linked)
                self.assertFalse(done, words)
                self.assertIn('core.hooksPath', words)
                self.assertEqual(hook.runtime.configured(repo), release)
                self.assertEqual(hook.state(repo)['hook'], 'in place')
                self.assertEqual((self.read(path), self.read(path + '.chained')), (wrapper, chain))
                self.assertEqual(hook.required_hooks(owner), {'pre-push'})

    def test_not_a_repository(self):
        self.assertEqual(hook.state(self.box)['hook'], 'not a repository')
        self.assertFalse(hook.install(self.box)[0])


class Places(Box):
    """Every hit names where it is, whatever the kind of credential and however long the path."""
    KINDS = {'a GitHub token': TOKEN, 'an npm token': 'np' + 'm_' + 'A1b2C3' * 6,
             'a Hugging Face token': 'h' + 'f_' + 'A1b2C3' * 6, 'a Slack token': 'xox' + 'b-' + '1234567890ab',
             'an Anthropic API key': 'sk-' + 'ant-' + 'A1b2' * 6,
             'a literal given to a secret name': 'client_' + 'secret = "' + 'A1b2' * 5 + '"'}

    def setUp(self):
        super().setUp()
        self.words('quokka\n')

    def test_a_commit_hit_names_its_place(self):
        path = 'settings/development.txt'
        for what, value in self.KINDS.items():
            with self.subTest(what):
                repo = self.repo(what.replace(' ', '-'))
                self.stage(repo, {path: f'clean\n{value}\n'})
                code, lines = hook.commit_hook('pre-commit', [], repo=repo)
                output = '\n'.join(lines)
                self.assertEqual(code, 1)
                self.assertIn(f'credential ({what}): {path}:2: [credential]', output)
                self.assertNotIn(value, output)

    def test_a_key_file_hit_names_its_file(self):
        repo = self.repo()
        self.stage(repo, {'deploy/server1.pem': 'clean\n'})
        code, lines = hook.commit_hook('pre-commit', [], repo=repo)
        self.assertEqual(code, 1)
        self.assertIn('  credential (a file that holds keys by its name): new file: deploy/server1.pem', lines)

    def test_a_path_that_is_itself_a_credential_stays_masked(self):
        repo = self.repo()
        self.stage(repo, {f'notes/{TOKEN}.txt': 'clean\n'})
        code, lines = hook.commit_hook('pre-commit', [], repo=repo)
        self.assertEqual(code, 1)
        self.assertNotIn(TOKEN, '\n'.join(lines))


class Interpreter(Box):
    def executable(self, *parts):
        path = os.path.join(self.box, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write('#!/bin/sh\n')
        os.chmod(path, 0o755)
        return path

    def link(self, target, *parts):
        path = os.path.join(self.box, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.symlink(target, path)
        return path

    def test_a_python3_inside_a_virtual_environment_is_passed_over(self):
        env = self.executable('app', 'venv', 'bin', 'python3')
        open(os.path.join(self.box, 'app', 'venv', 'pyvenv.cfg'), 'w').close()
        plain = self.executable('system', 'bin', 'python3')
        search = os.pathsep.join([os.path.dirname(env), os.path.dirname(plain)])
        self.assertEqual(hook.interpreter(search), plain)

    def test_a_python3_link_into_a_virtual_environment_is_passed_over(self):
        env = self.executable('app', 'venv', 'bin', 'python3')
        open(os.path.join(self.box, 'app', 'venv', 'pyvenv.cfg'), 'w').close()
        linked = self.link(env, 'links', 'python3')
        plain = self.executable('system', 'bin', 'python3')
        search = os.pathsep.join([os.path.dirname(linked), os.path.dirname(plain)])
        self.assertEqual(hook.interpreter(search), plain)

    def test_a_python3_link_through_a_linked_virtual_environment_is_passed_over(self):
        system = self.executable('system', 'bin', 'python3')
        env = self.link(system, 'app', 'venv', 'bin', 'python3')
        open(os.path.join(self.box, 'app', 'venv', 'pyvenv.cfg'), 'w').close()
        linked = self.link(env, 'links', 'python3')
        plain = self.executable('fallback', 'bin', 'python3')
        search = os.pathsep.join([os.path.dirname(linked), os.path.dirname(plain)])
        self.assertEqual(hook.interpreter(search), plain)

    def test_a_link_to_a_virtual_environment_bin_directory_is_passed_over(self):
        env = self.executable('app', 'venv', 'bin', 'python3')
        open(os.path.join(self.box, 'app', 'venv', 'pyvenv.cfg'), 'w').close()
        self.link(os.path.dirname(env), 'tools')
        plain = self.executable('fallback', 'bin', 'python3')
        search = os.pathsep.join([os.path.join(self.box, 'tools'), os.path.dirname(plain)])
        self.assertEqual(hook.interpreter(search), plain)

    def linked_environment(self):
        """An environment as venv makes it, its python3 a chain of links that ends outside, reached by a linked bin."""
        system = self.executable('system', 'bin', 'python3.12')
        self.link(system, 'app', 'venv', 'bin', 'python3.12')
        self.link('python3.12', 'app', 'venv', 'bin', 'python3')
        open(os.path.join(self.box, 'app', 'venv', 'pyvenv.cfg'), 'w').close()
        return self.link(os.path.join(self.box, 'app', 'venv', 'bin'), 'tools')

    def test_a_linked_bin_directory_whose_python3_is_a_link_is_passed_over(self):
        tools = self.linked_environment()
        plain = self.executable('fallback', 'bin', 'python3')
        search = os.pathsep.join([tools, os.path.dirname(plain)])
        self.assertEqual(hook.interpreter(search), plain)

    def test_a_python3_link_through_a_linked_bin_directory_is_passed_over(self):
        linked = self.link(os.path.join(self.linked_environment(), 'python3'), 'links', 'python3')
        self.assertTrue(hook._in_virtual_environment(linked))

    def test_a_relative_link_is_read_from_the_directory_that_holds_it(self):
        self.linked_environment()
        inner = self.link(os.path.join('..', '..', 'app', 'venv', 'bin', 'python3'), 'opt', 'bin', 'python3')
        self.link(os.path.dirname(inner), 'deep', 'er', 'tools')
        self.assertTrue(hook._in_virtual_environment(os.path.join(self.box, 'deep', 'er', 'tools', 'python3')))

    def test_a_linked_bin_directory_outside_one_keeps_its_path(self):
        system = self.executable('system', 'bin', 'python3.12')
        self.link('python3.12', 'system', 'bin', 'python3')
        tools = self.link(os.path.dirname(system), 'tools')
        self.assertEqual(hook.interpreter(tools), os.path.join(tools, 'python3'))

    def test_relative_links_through_a_virtual_environment_are_passed_over(self):
        system = self.executable('system', 'bin', 'python3')
        env = os.path.join(self.box, 'app', 'venv', 'bin', 'python3')
        linked = os.path.join(self.box, 'links', 'python3')
        self.link(os.path.relpath(system, os.path.dirname(env)), 'app', 'venv', 'bin', 'python3')
        open(os.path.join(self.box, 'app', 'venv', 'pyvenv.cfg'), 'w').close()
        self.link(os.path.relpath(env, os.path.dirname(linked)), 'links', 'python3')
        plain = self.executable('fallback', 'bin', 'python3')
        search = os.pathsep.join([os.path.dirname(linked), os.path.dirname(plain)])
        self.assertEqual(hook.interpreter(search), plain)

    def test_a_virtual_environment_link_to_an_outside_python_is_passed_over(self):
        plain = self.executable('system', 'bin', 'python3')
        env = self.link(plain, 'app', 'venv', 'bin', 'python3')
        open(os.path.join(self.box, 'app', 'venv', 'pyvenv.cfg'), 'w').close()
        with patch.object(hook.sys, 'executable', '/usr/bin/python3'):
            self.assertEqual(hook.interpreter(os.path.dirname(env)), '/usr/bin/python3')

    def test_a_python3_link_outside_one_keeps_its_path(self):
        versioned = self.executable('system', 'bin', 'python3.12')
        linked = self.link(versioned, 'stable', 'bin', 'python3')
        self.assertEqual(hook.interpreter(os.path.dirname(linked)), linked)

    def test_a_link_cycle_is_not_a_virtual_environment(self):
        first = os.path.join(self.box, 'cycle', 'first')
        second = os.path.join(self.box, 'cycle', 'second')
        os.makedirs(os.path.dirname(first))
        os.symlink('second', first)
        os.symlink('first', second)
        self.assertFalse(hook._in_virtual_environment(first))

    def test_the_first_python3_outside_one_is_taken(self):
        first = self.executable('one', 'bin', 'python3')
        second = self.executable('two', 'bin', 'python3')
        self.assertEqual(hook.interpreter(os.pathsep.join([os.path.dirname(first), os.path.dirname(second)])), first)

    def test_empty_entries_and_files_that_cannot_run_are_skipped(self):
        idle = self.executable('idle', 'python3')
        os.chmod(idle, 0o644)
        plain = self.executable('system', 'bin', 'python3')
        self.assertEqual(hook.interpreter(os.pathsep.join(['', os.path.dirname(idle), os.path.dirname(plain)])), plain)

    def test_with_none_on_the_path_a_virtual_environment_is_still_not_chosen(self):
        env = self.executable('app', 'venv', 'bin', 'python3')
        open(os.path.join(self.box, 'app', 'venv', 'pyvenv.cfg'), 'w').close()
        with patch.object(hook.sys, 'executable', env):
            self.assertEqual(hook.interpreter(os.path.dirname(env)), '/usr/bin/python3')

    def test_with_none_on_the_path_a_link_into_a_virtual_environment_is_not_chosen(self):
        env = self.executable('app', 'venv', 'bin', 'python3')
        open(os.path.join(self.box, 'app', 'venv', 'pyvenv.cfg'), 'w').close()
        linked = self.link(env, 'links', 'python3')
        with patch.object(hook.sys, 'executable', linked):
            self.assertEqual(hook.interpreter(''), '/usr/bin/python3')


if __name__ == '__main__':
    unittest.main()
