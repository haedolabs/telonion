"""Git's push and commit hooks, their installation, and the shared decision used by a live push preview.
Ordinary repository checks run first. Destination rules and transfer hooks require inspection first."""
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from functools import partial

from . import NAME, count, credits, fingerprint, listed, runtime, short_path
from .destinations import approved_files, destinations, endpoint, label, named_endpoint
from .receipts import inspection_record, save_receipt
from .scan import (OBJECT_ID, OLD, FindingLimit, GitError, ListError, advertised, cleaner, config, env, git,
                   own_words_path, present, read_commit, read_push, read_words, setting, typed_policy, words_path)

HOOKS = ('pre-push', 'pre-commit', 'commit-msg')
MARK = 'Telonion pre-push hook'
CHAINED = 'pre-push.chained'                       # a repository's own pre-push hook, kept beside Telonion's
TRANSFER_HOLD = 'the separate upload hook has no destination approval'
LAUNCHER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'bin', 'telonion')
def _in_virtual_environment(path):
    """Whether `path`, or any link it passes through, is in a virtual environment. An environment's own python3 is
    usually a link out of it, so a linked directory is resolved apart from the file: resolving both at once would skip
    the environment."""
    seen = set()
    for _ in range(40):
        path = os.path.abspath(path)
        if path in seen:
            return False
        seen.add(path)
        folder = os.path.realpath(os.path.dirname(path))
        if any(os.path.isfile(os.path.join(os.path.dirname(os.path.dirname(candidate)), 'pyvenv.cfg'))
               for candidate in (path, os.path.join(folder, os.path.basename(path)), os.path.realpath(path))):
            return True
        try:
            target = os.readlink(path)
        except OSError:
            return False
        path = os.path.join(folder, target)
    return False


def interpreter(search=None):
    """The python3 that hooks run: the first on PATH outside a virtual environment. A link on PATH survives upgrades
    that remove versioned paths; an environment belongs to whatever made it and goes away with it."""
    search = os.environ.get('PATH', '') if search is None else search
    for folder in search.split(os.pathsep):
        candidate = os.path.join(folder, 'python3')
        if folder and os.path.isfile(candidate) and os.access(candidate, os.X_OK) and \
                not _in_virtual_environment(candidate):
            return candidate
    if sys.executable and not _in_virtual_environment(sys.executable):
        return sys.executable
    return '/usr/bin/python3'


PY = interpreter()
LIMIT = 30                                         # hits listed for each kind; the rest are counted


def mark(name):
    """The words that mark a hook as Telonion's."""
    return f'Telonion {name} hook'


def old_mark(name):
    """The words that marked a hook as Telonion's under its old name, Push Gate: such a hook is Telonion's, out of
    date, and still runs it (bin/pushgate is the old name of bin/telonion)."""
    return f'Push Gate {name} hook'


def _ancestor(repo, older, newer):
    r = subprocess.run(['git', '--no-replace-objects', '-C', repo, 'merge-base', '--is-ancestor', older, newer],
                       capture_output=True,
                       stdin=subprocess.DEVNULL)
    if r.returncode not in (0, 1):
        raise GitError('git could not compare the two commits')
    return r.returncode == 0


def _executable(path):
    return bool(path and os.path.isfile(path) and os.access(path, os.X_OK))


def required_hooks(repo):
    names = set(config(repo, 'telonion.requiredHook', '--local'))
    if names.difference(HOOKS):
        raise GitError('the required hook settings could not be read')
    return names


def _check_chain(path, required):
    if required and not _executable(path):
        raise GitError('a required chained hook is missing or not executable')


def run_first(path, argv, stdin=None, *, required=False):
    """The repository's own hook, run as git runs one: the same arguments, the same input (`stdin`, or what this
    process was given), and its output where git's goes. -> its exit code, or None when there is none to run (git
    skips a hook file that is not executable, and so does this)."""
    _check_chain(path, required)
    if not required and not _executable(path):
        return None
    path = os.path.abspath(path)
    try:
        return subprocess.run([path, *argv], input=stdin, text=True).returncode
    except OSError:
        print(f"{NAME}: could not run the repository's hook", file=sys.stderr)
        return 1


def _lists(repo):
    """The word lists `repo` is read against, as one: (words, stops, notes). Words is None when there is no list,
    or when a list exists and cannot be read, which is a stop."""
    try:
        words = read_words(repo)
    except ListError as e:
        return None, [('error', str(e))], []
    except OSError:
        return None, [('error', 'a word list could not be read')], []
    if words is None:
        return None, [], ['no private word list: credentials were checked, private words were not']
    if words_path(repo) not in words.paths:
        return words, [], ["only this repository's own word list was read"]
    return words, [], []


def _hits(r):
    """A reading's hits as stops, (kind, words): LIMIT of each kind listed, and the rest counted."""
    # Every line is masked again before it is printed. The kind stands in parentheses because "a GitHub token: PLACE"
    # reads as a value given to a secret name, which masks the place.
    stops = []
    for kind, items, say in (('private', r['private'], lambda h: f'private word: {h[0]}: {h[1]}'),
                             ('credential', r['credentials'], lambda h: f'credential ({h[1]}): {h[0]}: {h[2]}'),
                             ('code', r.get('code', []),
                              lambda h: f'a file that runs code on a host or on install: {h[0]}: {h[1]}'),
                             ('credit', r.get('credits', []), lambda h: f'{h[0]}: {h[1]} credits an assistant')):
        stops += [(kind, say(h)) for h in items[:LIMIT]]
        if kind in r.get('finding_truncated', ()):
            stops.append((kind, 'inspection stopped at the finding limit; later content was not read'))
        elif len(items) > LIMIT:
            stops.append((kind, f'... and {len(items) - LIMIT} more'))
    return stops


def _allow(repo, clean):
    own = own_words_path(repo)
    return (f'  Text that may be public gets an `allow:` line in the word list ({short_path(words_path(repo), clean)})'
            + (f", or, for this repository alone, in its own ({short_path(own, clean)})." if own else '.'))


def _read_updates(repo, refs, remote, url, words, stops, notes):
    """The exact updates Git supplied. A failed remote listing broadens the scan to the full history."""
    clean = cleaner(words)
    rewrite_ok = env('ALLOW_REWRITE') == '1' or setting(repo, 'allowRewrite', '--type=bool')[-1:] == ['true']
    tips, stop, names = [], [], []
    for line in refs.split('\n'):
        if not line:
            continue
        f = line.split()
        if len(f) != 4 or not OBJECT_ID.fullmatch(f[1]) or not OBJECT_ID.fullmatch(f[3]) or len(f[1]) != len(f[3]):
            raise GitError('a proposed ref update could not be read')
        _, lsha, rref, rsha = f
        zero = '0' * len(lsha)
        if lsha == zero:
            if rref.startswith('refs/heads/') and not rewrite_ok:
                stops.append(('rewrite', f'the push deletes {clean(rref)} on {remote}'))
            continue
        if rsha != zero:
            stop.append(rsha)
            if not rewrite_ok and not present(repo, [rsha]):
                stops.append(('rewrite', f'{remote} holds {rsha[:7]} on {clean(rref)}, which this checkout does not have: '
                                         f'fetch and look at it first'))
            elif not rewrite_ok and rref.startswith('refs/heads/') and not _ancestor(repo, rsha, lsha):
                stops.append(('rewrite', f'the push rewrites {clean(rref)} on {remote} (a force push)'))
        tips.append(lsha)
        names.append(rref)
    advertised_objects = []
    receiver_listing = 'not_used'
    if tips:
        try:
            advertised_objects = advertised(repo, url)
            stop += advertised_objects
            receiver_listing = 'verified'
        except GitError:
            stop = []
            receiver_listing = 'fallback'
            notes.append('could not list the remote refs; the full outgoing history was read')
    try:
        reading = read_push(repo, tips, stop, words, setting(repo, 'allowCode', both=True), tag_refs=(), ref_names=names,
                            credit_check=partial(credits.in_message, limit=LIMIT) if credits.on(repo) else None,
                            advertised_objects=advertised_objects, finding_limit=LIMIT)
    except FindingLimit as limit:
        reading = limit.reading
    reading['ref_updates'] = len(refs.splitlines())
    reading['receiver_listing'] = receiver_listing
    return reading


def _check_files(r, name, key, mode, approvals, stops, notes):
    opaque = r['opaque']
    if not opaque:
        return
    notes.append(f"{count(len(opaque), 'opaque file version')}; readable blob text checked")
    approved = 0
    for path, version, sha, kind in opaque:
        if kind == 'LFS' and mode:
            stops.append(('LFS', f'{sha[:7]} {path}: the separate LFS transfer has not been inspected'))
        elif mode == 'release':
            if kind == 'submodule':
                stops.append(('file', f'{sha[:7]} {path}: the submodule contents are outside this inspection'))
            elif fingerprint(name, key, version) in approvals:
                approved += 1
            else:
                stops.append(('file', f'{sha[:7]} {path}: this version has no approval for release'))
    r['approved_files'] = approved
    if approved:
        notes.append(f"{count(approved, 'file version')} approved for this release destination")
    if not mode and any(kind == 'LFS' for _, _, _, kind in opaque):
        notes.append('LFS pointer text read; the separate LFS payload was not inspected')


def transfer_hook(repo, path):
    """Recognize the standard LFS uploader or one marked with telonion.transferHook."""
    if not path or not os.path.isfile(path) or not os.access(path, os.X_OK):
        return False
    if config(repo, 'telonion.transferHook', '--type=bool')[-1:] == ['true']:
        return True
    with open(path, 'rb') as f:
        body = f.read(65536)
    return b'git lfs pre-push' in body or b'git-lfs pre-push' in body


def _push_lines(repo, remote, r, words, stops, notes):
    kinds = {k for k, _ in stops}
    read = (f"{count(r['commits'], 'commit')}, {count(r['lines'], 'added line')}, and "
            f"{count(r['files'], 'new file name')}") if r is not None else None
    if not stops:
        found = 'no private-word or credential matches' if words is not None else 'no credential matches'
        if r is not None and 'credits' in r:
            found += ', and no credit lines'
        return [f'{NAME}: {read or "nothing new"} read for {remote}: {found}', *('  ' + n for n in notes)]
    lines = [f'{NAME}: the push to {remote} is stopped']
    if read:
        lines.append(f'  {read} read')
    lines += [f'  {w}' for _, w in stops[:LIMIT * 3]]
    if len(stops) > LIMIT * 3:
        lines.append(f'  ... and {len(stops) - LIMIT * 3} more')
    if kinds & {'private', 'credential', 'code'}:
        lines.append('  A hit stays in the commit that added it, and a later commit does not remove it: amend, squash, '
                     'or rebase that commit before it leaves.')
    if 'private' in kinds:
        lines.append(_allow(repo, cleaner(words)))
    if 'credential' in kinds:
        lines.append('  A credential that was ever pushed anywhere is revoked, not only removed.')
    if 'code' in kinds:
        lines.append('  A file meant to run code: git config --add telonion.allowCode <path or pattern>')
    if 'credit' in kinds:
        lines.append("  A credit line stays in the commit that has it: reword that commit's message before it leaves. "
                     'Where co-authors are people: git config telonion.holdCredits false')
    if 'rewrite' in kinds:
        lines.append('  A rewrite or a deletion on purpose: TELONION_ALLOW_REWRITE=1 for one push.')
    return lines + [f'  {n}' for n in notes]


def inspect_push(argv, refs, repo, first=None, preview=False):
    """One decision for the negotiated push, whether called by Git or its dry-run preview."""
    remote, words, r, policy = 'the destination', None, None, 'unread'
    stops, notes, code = [], [], 0
    try:
        typed_policy(repo)
        rules = destinations(repo)
        policy = 'unapproved' if rules else 'default'
        required = 'pre-push' in required_hooks(repo)
        _check_chain(first, required)
        check_pinned_hook(repo)
        transfer = transfer_hook(repo, first)
        deferred = bool(rules) or transfer
        if not preview and not deferred:
            own = run_first(first, argv, refs, required=required)
            if own:
                code = own
                stops.append(('hook', f"this repository's own pre-push check ({CHAINED}) stopped the push, "
                                      f'so {NAME} did not read it'))
            elif own == 0:
                notes.append(f"this repository's own pre-push check ran first and passed ({CHAINED})")
        if not stops:
            words, stops, more = _lists(repo)
        if not stops:
            if len(argv) != 2:
                raise GitError('Git did not identify the push destination')
            name, url = argv
            remote = cleaner(words)(label(name) if name != url else 'the destination')
            key = endpoint(repo, url)
            mode, bound = rules.get(name, (None, None))
            if rules and (mode in (None, 'removed') or bound != key or named_endpoint(repo, name) != key):
                stops.append(('destination', 'the destination is not approved; review its push URL'))
            else:
                if mode:
                    policy = mode
                    notes.append(f'approved destination ({mode})')
                if mode == 'release' and not (words and words.words):
                    raise GitError('the release requires a private-word policy with blocking patterns')
                approvals = approved_files(repo) if mode == 'release' else set()
                r = _read_updates(repo, refs, remote, url, words, stops, notes)
                notes += more
                stops += _hits(r)
                _check_files(r, name, key, mode, approvals, stops, notes)
                if mode and transfer:
                    stops.append(('transfer', TRANSFER_HOLD))
        if not stops and not preview and deferred:
            own = run_first(first, argv, refs, required=required)
            if own:
                code = own
                stops.append(('hook', "the repository's own pre-push hook stopped the push after inspection"))
            elif own == 0:
                notes.append("the repository's own pre-push hook passed after inspection")
    except (GitError, OSError) as e:
        stops.append(('error', str(e) if isinstance(e, GitError) else 'the inspection could not be completed'))
    code = code or int(bool(stops))
    clean = cleaner(words)
    lines = [clean(line) for line in _push_lines(repo, remote, r, words, stops, notes)]
    record = inspection_record('preview' if preview else 'hook', remote, code, {k for k, _ in stops}, r,
                               policy, words is not None)
    return code, lines, record


def prepush(argv, refs, repo=None, first=None, save=False):
    repo = repo or os.getcwd()
    code, lines, record = inspect_push(argv, refs, repo, first)
    if save:
        try:
            save_receipt(repo, record)
        except (OSError, GitError):
            return 1, lines + [f'{NAME}: the requested receipt could not be saved; the push is stopped']
    return code, lines


def commit_hook(name, argv, repo=None, first=None):
    """git's pre-commit hook (`name` 'pre-commit': what the commit adds, as staged, and who it is by) or its commit-msg
    hook ('commit-msg': the message, in the file git names as the first argument), read against the word lists and
    the credential formats. `first` is the repository's own hook of that name, run before anything is read; when it
    stops the commit, nothing is read. Nothing is read either when the repository's telonion.checkCommits is false.
    -> (code, lines): 0 lets the commit go."""
    chained = f'{name}.chained'
    repo = repo or os.getcwd()
    check_pinned_hook(repo)
    typed_policy(repo)
    own = run_first(first, argv, required=name in required_hooks(repo))
    if own:
        return own, [f"{NAME}: this repository's own {name} check ({chained}) stopped the commit, so {NAME} did not read it"]
    if setting(repo, 'checkCommits', '--type=bool')[-1:] == ['false']:
        return 0, ([f'{NAME}: the commit check is off in this repository (telonion.checkCommits)']
                   if name == 'pre-commit' else [])
    notes = [f"this repository's own {name} check ran first and passed ({chained})"] if own == 0 else []
    words, stops, more = _lists(repo)
    if stops:
        return 1, [f'{NAME}: the commit is stopped', *('  ' + reason for _, reason in stops)]
    r = found_credits = None
    try:
        if name == 'pre-commit':
            r = read_commit(repo, words, finding_limit=LIMIT)
        else:
            if not argv:
                raise OSError('git named no message file')
            # Git does not pass its effective cleanup options to commit-msg. Check the whole draft.
            with open(argv[0], encoding='utf-8', errors='replace') as f:
                message = f.read()
            if credits.on(repo):
                found_credits = credits.in_message(message, limit=LIMIT)
            r = read_commit(repo, words, staged=False, message=message, finding_limit=LIMIT)
    except FindingLimit as limit:
        r = limit.reading
    except GitError as e:
        stops.append(('error', f'could not read what the commit adds: {e}'))
    except OSError:
        stops.append(('error', 'could not read the commit message'))
    if r:
        if found_credits is not None:
            if len(found_credits) >= LIMIT:
                r['finding_truncated'] = sorted(set(r['finding_truncated']) | {'credit'})
            r['credits'] = found_credits
            r['finding_counts']['credit_line'] = len(found_credits)
        stops += _hits(r)
        notes += more
    if not stops:
        read = (f"{count(r['lines'], 'added line')} and {count(r['files'], 'new file name')} read for the commit"
                if name == 'pre-commit' else 'the commit message read')
        found = 'nothing private and no credentials' if words is not None else 'no credentials'
        if 'credits' in r:
            found = found.replace(' and no credentials', ', no credentials,') + ' and no credit lines'
        return 0, [f'{NAME}: {read}: {found}'] + [f'  {n}' for n in notes]
    clean = cleaner(words)
    kinds = {k for k, _ in stops}
    lines = [f'{NAME}: the commit is stopped'] + [f'  {clean(w)}' for _, w in stops]
    if kinds & {'private', 'credential', 'credit'}:
        lines.append('  Nothing was committed: take it out of ' + ('what is staged' if name == 'pre-commit' else
                                                                   'the message') + ', then commit again.')
    if 'private' in kinds:
        lines.append(_allow(repo, clean))
        lines.append('  A repository that holds private words on purpose, and is never made public: '
                     'git config telonion.checkCommits false (its pushes are still read).')
    if 'credential' in kinds:
        lines.append('  A credential belongs in no commit: keep it outside the repository.')
    return 1, [clean(line) for line in lines + [f'  {n}' for n in notes]]


# The hooks in a repository.

def hook_paths(repo):
    """Where git looks for each of Telonion's hooks in this repository (core.hooksPath and worktrees taken into
    account): {name: path}, or None when `repo` is not a git repository."""
    r = subprocess.run(['git', '-C', repo, 'rev-parse', *[a for n in HOOKS for a in ('--git-path', f'hooks/{n}')]],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    found = r.stdout.strip().split('\n') if r.returncode == 0 else []
    if len(found) != len(HOOKS):
        return None
    base = os.path.abspath(repo)
    return {n: p if os.path.isabs(p) else os.path.normpath(os.path.join(base, p)) for n, p in zip(HOOKS, found)}


def hook_path(repo, name='pre-push'):
    """Where git looks for this repository's hook `name`, or None when `repo` is not a git repository."""
    paths = hook_paths(repo)
    return paths[name] if paths else None


def hook_body(name='pre-push', release=None):
    """The hook Telonion writes as `name`."""
    command = shlex.join(runtime.command(PY, release) if release else [PY, LAUNCHER])
    if name == 'pre-push':
        return ('#!/bin/sh\n'
                f'# {MARK} (written by telonion install): every push from this repository is read before it leaves.\n'
                f'# The repository keeps its own pre-push hook beside this file as {CHAINED}.\n'
                f'exec {command} hook --first "$(dirname "$0")/{CHAINED}" -- "$@"\n')
    what = {'pre-commit': 'what each commit adds is read before the commit is made',
            'commit-msg': "each commit's message is read before the commit is made"}[name]
    return ('#!/bin/sh\n'
            f'# {mark(name)} (written by telonion install): {what}.\n'
            f'# A {name} hook the repository had of its own runs first: {name}.chained, beside this file.\n'
            f'exec {command} hook --as {name} --first "$(dirname "$0")/{name}.chained" '
            f'-- "$@"\n')


def _read(path):
    try:
        with open(path, 'rb') as f:
            return f.read()
    except (FileNotFoundError, IsADirectoryError):
        return None


def _generated_wrapper(text, name):
    """Recognize only the shell wrapper family Telonion and Push Gate wrote, not a marker in another program."""
    if text is None or b'\0' in text:
        return False
    normalized = text.replace(b'\r\n', b'\n')
    lines = normalized.splitlines(keepends=True)
    if len(lines) < 3 or lines[0] != b'#!/bin/sh\n':
        return False
    markers = (f'# {mark(name)}'.encode(), f'# {old_mark(name)}'.encode())
    if not any(lines[1].startswith(marker) for marker in markers):
        return False
    starts = [index for index, line in enumerate(lines[2:], 2) if line.startswith(b'exec ')]
    if len(starts) != 1:
        return False
    command = b''.join(lines[starts[0]:])
    chained = f'--first "$(dirname "$0")/{name}.chained"'.encode()
    return (b' hook ' in command and chained in command and command.rstrip(b'\n').endswith(b'"$@"'))


_NEEDS_UPDATE = ('out of date', 'not executable', 'command unavailable')
_RESTORE_SUFFIX = '.telonion-restoring'


def _command_available(launcher=None):
    launcher = launcher or LAUNCHER
    return (os.path.isfile(PY) and os.access(PY, os.X_OK) and
            os.path.isfile(launcher) and os.access(launcher, os.R_OK))


def check_pinned_hook(repo):
    release = runtime.configured(repo)
    if release and (not runtime.verified(release) or not os.path.samefile(LAUNCHER, runtime.launcher(release))):
        raise GitError('the hook command does not match the pinned installation')


def hook_kind(path, name, release=None):
    if not os.path.lexists(path):
        return 'none'
    if os.path.islink(path) or not os.path.isfile(path):
        return "another tool's"
    text = _read(path)
    if not _generated_wrapper(text, name):
        return "another tool's"
    try:
        expected = hook_body(name, release).encode('utf-8')
    except (OSError, UnicodeError):
        return 'command unavailable'
    if text != expected:
        return 'out of date'
    if not os.access(path, os.X_OK):
        return 'not executable'
    return 'in place' if _command_available(runtime.launcher(release) if release else LAUNCHER) else 'command unavailable'


def _write_hook(path, name='pre-push', release=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.telonion-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(hook_body(name, release))
        os.chmod(tmp, 0o755)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _hooks(names):
    """'the pre-push hook', 'the pre-commit and commit-msg hooks'."""
    return f'the {listed(names)} {"hook" if len(names) == 1 else "hooks"}'


def state(repo):
    """Telonion's hooks in `repo`, or 'not a repository'. For each of HOOKS (`hooks`: {name: {hook, path,
    chained}}): 'in place', 'out of date' (Telonion's, written for another place or Python), "another tool's", or
    'none', with where it is and whether the repository's own hook of that name is chained beside it; the pre-push
    hook's are also at the top. Also the repository's remotes, core.hooksPath, and whether its commits are read
    (`commits`: telonion.checkCommits is not false)."""
    paths = hook_paths(repo)
    if paths is None:
        return dict(hook='not a repository', path=None, chained=False, hooks={}, remotes=[], hooks_path=None,
                    commits=False)
    release = runtime.configured(repo)
    required = required_hooks(repo)
    hooks = {n: dict(hook=hook_kind(p, n, release), path=p, chained=os.path.lexists(p + '.chained'),
                     chain_missing=n in required and not _executable(p + '.chained')) for n, p in paths.items()}
    remotes = subprocess.run(['git', '-C', repo, 'remote'], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL).stdout.split()
    hooks_path = config(repo, 'core.hooksPath')
    return dict(hooks['pre-push'], hooks=hooks, release=release, verified=not release or runtime.verified(release),
                remotes=remotes, hooks_path=hooks_path[-1] if hooks_path else None,
                commits=setting(repo, 'checkCommits', '--type=bool')[-1:] != ['false'], old=old_names(repo),
                transfer=transfer_hook(repo, paths['pre-push'] + '.chained'))


def _local_keys(repo, section):
    r = subprocess.run(['git', '-C', repo, 'config', '--local', '--name-only', '--get-regexp', rf'^{section}\.'],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return r.stdout.split() if r.returncode == 0 else []


def old_names(repo):
    """What this repository keeps under Telonion's old name, Push Gate, and `telonion install` moves: its own word list
    (info/pushgate-words) and its own settings (pushgate.*). All are still read where the new names are not set."""
    found = []
    own = own_words_path(repo)
    if own and os.path.basename(own) == f'{OLD}-words':
        found.append(f'info/{OLD}-words')
    if _local_keys(repo, OLD):
        found.append(f'{OLD}.* settings')
    return found


def move_old_names(repo):
    """This repository's own word list and settings moved from Push Gate's names to Telonion's, in place: the list is
    renamed (its lines are not read), and the settings move when the repository has none of the new name yet (else
    the old ones stay, and are read where the new are not set). -> the names moved, in words."""
    moved = []
    own = own_words_path(repo)
    if own and os.path.basename(own) == f'{OLD}-words':
        new = os.path.join(os.path.dirname(own), 'telonion-words')
        if not os.path.lexists(new):
            os.rename(own, new)
            moved.append(f'info/{OLD}-words to info/telonion-words')
    if _local_keys(repo, OLD) and not _local_keys(repo, 'telonion'):
        r = subprocess.run(['git', '-C', repo, 'config', '--local', '--rename-section', OLD, 'telonion'],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if r.returncode == 0:
            moved.append(f'{OLD}.* settings to telonion.*')
    return moved


def _same_entry(first, second):
    try:
        return os.path.samestat(os.lstat(first), os.lstat(second))
    except FileNotFoundError:
        return False


def _finish_restoration(repo, name, hook, required):
    path = hook['path']
    chain, saved = path + '.chained', path + _RESTORE_SUFFIX
    if not _executable(saved):
        raise GitError('the saved repository hook is not executable')
    if hook['chained']:
        if not required or hook['hook'] not in ('in place', *_NEEDS_UPDATE) or not _same_entry(saved, chain):
            raise GitError('the interrupted hook restoration could not be verified')
        os.replace(chain, path)
    elif not _same_entry(saved, path):
        raise GitError('the interrupted hook restoration could not be verified')
    if required:
        git(repo, 'config', '--local', '--fixed-value', '--unset-all', 'telonion.requiredHook', name)
    os.unlink(saved)


def _resume_restorations(repo, s):
    pending = [(n, h) for n, h in s['hooks'].items() if os.path.lexists(h['path'] + _RESTORE_SUFFIX)]
    if not pending:
        return s
    required = required_hooks(repo)
    for name, hook in pending:
        _finish_restoration(repo, name, hook, name in required)
    return state(repo)


def _management_cleaner(repo, *, require_repo=False):
    """Installation can repair an unconfigured repository; an unreadable policy withholds its locations."""
    try:
        return cleaner(read_words(repo, require_repo=require_repo))
    except (GitError, OSError, UnicodeError):
        return lambda path: '[path]'


def install(repo, update=False, pin=False, repair=False):
    """Telonion's hooks written into `repo`: pre-push, pre-commit, and commit-msg. A hook of one of those names that
    the repository has of its own is kept beside Telonion's as <name>.chained. Nothing is
    written when core.hooksPath sends git to a shared folder, or when another tool's hook stands where Telonion's
    was with a different one chained beside it. With `update`, the pre-push hook is put in place and the commit hooks
    only where Telonion's (or Push Gate's) already are: no commit check is added. -> (done, words)."""
    if repair:
        if pin:
            raise GitError('--repair uses the already selected pin and cannot be combined with --pin')
        selected = runtime.configured(repo)
        if not selected:
            raise GitError('no pinned hook installation is selected')
        runtime.repair(selected)
    s = state(repo)
    clean = _management_cleaner(repo, require_repo=s['path'] is not None)
    if s['path'] is None:
        return False, f'{clean(os.fspath(repo))} is not a git repository'
    if not _command_available():
        return False, 'the hook command is unavailable: restore Python and the Telonion launcher first'
    if s['hooks_path'] is not None:
        return False, (f'core.hooksPath is set ({clean(s["hooks_path"])}): git runs hooks from there for every '
                       'repository that uses it. A pre-push, pre-commit, or commit-msg hook there can run: '
                       f'{shlex.quote(clean(PY))} {shlex.quote(clean(LAUNCHER))} hook --as <its name> -- "$@"')
    s = _resume_restorations(repo, s)
    for n, h in s['hooks'].items():
        if h['chain_missing']:
            return False, f'restore the required {n}.chained hook and its execute permission first'
        if os.path.islink(h['path']) and not os.path.exists(h['path']):
            return False, f'the {n} hook is a dangling symbolic link; resolve its ownership before installation'
        if h['hook'] == "another tool's" and h['chained']:
            path, chain = h['path'], h['path'] + '.chained'
            if (_read(path) != _read(chain) or os.path.islink(chain) and not os.path.exists(chain)
                    or os.access(path, os.X_OK) != os.access(chain, os.X_OK)):
                return False, (f"another tool's {n} hook is at {clean(path)}, and the {n}.chained beside it is a "
                               f'different or unusable one: look at both, keep the one this repository needs as '
                               f'{n}.chained, then run telonion install again')
    release = runtime.pin() if pin else s['release']
    if release and not runtime.verified(release):
        return False, 'the pinned hook installation does not match its digest'
    if release != s['release']:
        git(repo, 'config', '--local', 'telonion.hookRelease', release)
    written = []
    for n, h in s['hooks'].items():
        if update and n != 'pre-push' and h['hook'] not in ('in place', *_NEEDS_UPDATE):
            continue
        chain = h['path'] + '.chained'
        if h['hook'] == "another tool's" and not h['chained']:
            os.link(h['path'], chain, follow_symlinks=False)
        if _executable(chain):
            git(repo, 'config', '--local', '--fixed-value', '--replace-all', 'telonion.requiredHook', n, n)
        if h['hook'] == 'in place' and release == s['release']:
            continue
        _write_hook(h['path'], n, release)
        written.append(n)
    folder = short_path(os.path.dirname(s['path']), clean)
    present = [n for n in HOOKS if n in written or s['hooks'][n]['hook'] == 'in place']
    if written:
        words = (f'{_hooks(written)} written ({folder}): every push and every commit from here is read first'
                 if len(present) == len(HOOKS) else
                 f'{_hooks(written)} written ({folder}): every push from here is read first')
    else:
        words = (f'the hooks are in place ({folder})' if len(present) == len(HOOKS)
                 else f'{_hooks(present)} {"is" if len(present) == 1 else "are"} in place ({folder})')
    moved = move_old_names(repo)
    if moved:
        words += f'; moved to the new name: {listed(moved)}'

    chained = [n for n in HOOKS if os.path.lexists(s['hooks'][n]['path'] + '.chained')]
    if chained:
        after = ('pre-push' in chained and
                 (destinations(repo) or transfer_hook(repo, s['hooks']['pre-push']['path'] + '.chained')))
        order = 'in the chain' if after else 'first'
        words += (f"; this repository's own {listed(chained)} {'hook runs' if len(chained) == 1 else 'hooks run'} "
                  f"{order} ({', '.join(n + '.chained' for n in chained)})")
        if after:
            words += '; the pre-push hook waits for inspection'
    return True, words


def uninstall(repo):
    """Telonion's hooks taken out of `repo`, and the repository's own hooks put back in their place; another tool's
    hook is left. -> (done, words): not done when another tool's hook stands where Telonion's was and the
    repository's own is still chained beside it, for a person to sort out."""
    s = state(repo)
    clean = _management_cleaner(repo, require_repo=s['path'] is not None)
    if s['path'] is None:
        return False, f'{clean(os.fspath(repo))} is not a git repository'
    if s['hooks_path'] is not None:
        return False, 'core.hooksPath is set: the hooks and repository settings were left in place'
    s = _resume_restorations(repo, s)
    out, back = [], []
    if any(h['chain_missing'] for h in s['hooks'].values()):
        return False, 'restore the required chained hook before uninstalling'
    required = required_hooks(repo)
    for n, h in s['hooks'].items():
        if h['hook'] in ('in place', *_NEEDS_UPDATE):
            if h['chained']:
                chain = h['path'] + '.chained'
                if n in required:
                    # Keep the original inode identifiable until Git has retired its requirement.
                    os.link(chain, h['path'] + _RESTORE_SUFFIX, follow_symlinks=False)
                    _finish_restoration(repo, n, h, required=True)
                else:
                    os.replace(chain, h['path'])
                back.append(n)
            else:
                os.remove(h['path'])
            out.append(n)
    left = [n for n, h in s['hooks'].items() if h['hook'] == "another tool's"]
    stuck = [n for n in left if s['hooks'][n]['chained']]
    if s['release'] and not stuck:
        git(repo, 'config', '--local', '--unset-all', 'telonion.hookRelease')
    folder = short_path(os.path.dirname(s['path']), clean)
    words = [f'{_hooks(out)} taken out ({folder})'] if out else []
    if back:
        words.append(f"this repository's own {listed(back)} {'hook' if len(back) == 1 else 'hooks'} put back in "
                     f"{'its place' if len(back) == 1 else 'their places'}")
    if left:
        words.append(f"another tool's {listed(left)} {'hook' if len(left) == 1 else 'hooks'} left as "
                     f"{'it is' if len(left) == 1 else 'they are'}")
    if stuck:
        words.append(f"{listed(n + '.chained' for n in stuck)} still beside {'it' if len(left) == 1 else 'them'}: "
                     f'look at both, and keep the one this repository needs')
    return not stuck, (', and '.join(words) if words else f'no Telonion hook here ({folder})')


# The hooks in git's template, for every repository made or cloned after them.

def _global(key, *kind):
    """One effective global value and the file that supplied it, following includes explicitly."""
    r = subprocess.run(['git', 'config', '--global', '--includes', '--show-origin', *kind, '--get-all', key],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if r.returncode == 1 and not r.stdout:
        return None, None
    if r.returncode:
        raise GitError('git template settings could not be read')
    records = r.stdout.splitlines()
    if len(records) != 1:
        raise GitError('git template settings are ambiguous')
    origin, separator, value = records[0].partition('\t')
    if not separator or not value:
        raise GitError('git template settings could not be read')
    return value, origin.removeprefix('file:')


def own_template():
    """Telonion's own template folder, made when git has none set."""
    return os.path.join(os.path.expanduser('~'), '.config', 'telonion', 'template')


def old_template():
    """The template folder Telonion made under its old name, Push Gate."""
    return os.path.join(os.path.expanduser('~'), '.config', OLD, 'template')


def _same(a, b):
    return os.path.realpath(a) == os.path.realpath(b)


def _git_template():
    """git's default template folder (beside its programs), or None."""
    r = subprocess.run(['git', '--exec-path'], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    d = os.path.normpath(os.path.join(r.stdout.strip(), '..', '..', 'share', 'git-core', 'templates'))
    return d if r.returncode == 0 and os.path.isdir(d) else None


def _template_hooks(folder):
    hooks = {}
    for name in HOOKS:
        path = os.path.join(folder, 'hooks', name)
        if os.path.lexists(path) and not os.path.isfile(path):
            hooks[name] = "another tool's"
        else:
            hooks[name] = hook_kind(path, name)
    return hooks


def template_state():
    """Whether repositories made from now on get Telonion's hooks: git's template folder (init.templateDir, a global
    setting), or None, and each hook there (`hooks`: {name: 'in place', 'out of date', "another tool's", or
    'none'}); the pre-push hook's is also `hook`."""
    d, origin = _global('init.templateDir', '--type=path')
    if not d:
        return dict(dir=None, origin=None, hook='none', hooks={n: 'none' for n in HOOKS})
    d = os.path.expanduser(d)
    hooks = _template_hooks(d)
    return dict(dir=d, origin=origin, hook=hooks['pre-push'], hooks=hooks)


def template_on(update=False):
    """Telonion's hooks in git's template, so `git init` and `git clone` give them to every repository from now on.
    When git has no template folder set, Telonion makes its own from git's default template and sets
    init.templateDir. Nothing is written when another tool's hook of one of those names is there. With `update`, the
    pre-push hook is put in place and the commit hooks only where Telonion's (or Push Gate's) already are.
    -> (done, words)."""
    t = template_state()
    clean = _management_cleaner('.')
    if not _command_available():
        return False, 'the hook command is unavailable: restore Python and the Telonion launcher first'
    d = t['dir'] or own_template()
    hooks = t['hooks']
    if t['dir'] is None:
        default = _git_template()
        if default and not os.path.lexists(d):
            shutil.copytree(default, d, symlinks=True)
        hooks = _template_hooks(d)
    other = [n for n, k in hooks.items() if k == "another tool's"]
    if other:
        return False, (f"git's template ({short_path(d, clean)}) has another tool's {listed(other)} "
                       f"{'hook' if len(other) == 1 else 'hooks'}: its hooks were left in place")
    moved = False
    old = None
    if t['dir'] and _same(d, old_template()):
        if os.path.lexists(own_template()):
            return False, 'both old and current Telonion template folders exist; resolve their ownership first'
        new = own_template()
        os.makedirs(os.path.dirname(new), exist_ok=True)
        shutil.copytree(d, new, symlinks=True)
        old, d, moved = d, new, True
        hooks = _template_hooks(d)
    for n, k in hooks.items():
        if k != 'in place' and not (update and n != 'pre-push' and k not in _NEEDS_UPDATE):
            _write_hook(os.path.join(d, 'hooks', n), n)
    if t['dir'] is None or moved:
        command = ['git', 'config', '--global'] if not moved else ['git', 'config', '--file', t['origin']]
        r = subprocess.run([*command, '--replace-all', 'init.templateDir', d], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL)
        if r.returncode:
            if moved:
                shutil.rmtree(d, ignore_errors=True)
            return False, 'could not set init.templateDir'
        if old is not None:
            shutil.rmtree(old)
    return True, (f"repositories made or cloned from now on get the hooks from git's template ({short_path(d, clean)})"
                  + (f' (moved from {short_path(old_template(), clean)})' if moved else ''))


def template_off():
    """Telonion's hooks taken out of git's template; Telonion's own template folder is unset as well, unless another
    tool's hook is there. -> (done, words)."""
    t = template_state()
    ours = [n for n, k in t['hooks'].items() if k in ('in place', *_NEEDS_UPDATE)]
    if not ours:
        return True, "git's template has no Telonion hook"
    for n in ours:
        os.remove(os.path.join(t['dir'], 'hooks', n))
    if ("another tool's" not in t['hooks'].values()
            and (_same(t['dir'], own_template()) or _same(t['dir'], old_template()))):
        command = (['git', 'config', '--file', t['origin']] if t.get('origin')
                   else ['git', 'config', '--global'])
        r = subprocess.run([*command, '--unset-all', 'init.templateDir'], capture_output=True,
                           stdin=subprocess.DEVNULL)
        if r.returncode:
            return False, "the hooks were taken out of git's template, but init.templateDir could not be unset"
        return True, "the hooks taken out of git's template, and git uses its default template again"
    folder = short_path(t['dir'], _management_cleaner('.'))
    return True, f"the hooks taken out of git's template ({folder})"
