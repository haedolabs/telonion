"""What a push makes public, read before it leaves (every commit the remote does not hold, each on its own), and what
the next commit adds, read before it is made.

The same text is read two ways. Private words: lists kept outside every repository, one pattern a line, with `allow:`
lines for text that may appear and `include:` lines that read other lists as part of them. Credentials: tokens and keys
by their fixed formats, files that hold them by name, and new files that make code run on a hosting service or on
install.

Nothing found is printed in full. Each hit names its place, and the word or credential in it is masked, so output that
lands in a terminal log or an assistant's transcript does not repeat what the check exists to keep private.
"""
import fnmatch
import io
import json
import os
import re
import secrets
import subprocess
import threading
import warnings
from functools import lru_cache

from . import fingerprint, short_path
from .content import scan_stream

ZERO = '0' * 40
EXCERPT = 160                                      # characters of a line shown with a hit, after masking


class GitError(RuntimeError):
    """A git command failed: what it was reading is unknown, so it is never a clean reading."""


class FindingLimit(RuntimeError):
    """A conclusive interactive hold, carrying the partial reading at its finding limit."""
    def __init__(self, reading):
        super().__init__('interactive finding limit reached')
        self.reading = reading


def git(repo, *args, stdin=None, timeout=None, env=None, binary=False, with_stderr=False):
    """Git's output, optionally with stderr for verification. Never relay Git's diagnostics."""
    io = dict(input=stdin) if stdin is not None else dict(stdin=subprocess.DEVNULL)
    try:
        r = subprocess.run(['git', '--no-replace-objects', '-C', repo, '-c', 'core.quotePath=false', *args], capture_output=True,
                            encoding=None if binary else 'utf-8', errors=None if binary else 'replace',
                            timeout=timeout, env=env, **io)
    except subprocess.TimeoutExpired:
        raise GitError(f'git {args[0]}: no answer in {timeout} s')
    except OSError:
        raise GitError('git could not be started') from None
    if r.returncode:
        raise GitError(f'git {args[0]} failed (exit {r.returncode})')
    return (r.stdout, r.stderr) if with_stderr else r.stdout


def config_records(repo, *args, git_env=None):
    """NUL-delimited Git config output. A query with no matches returns no records."""
    where = ['-C', repo] if repo and (git_env is not None or os.path.isdir(repo)) else []
    r = subprocess.run(['git', *where, 'config', '-z', *args], capture_output=True,
                       stdin=subprocess.DEVNULL, env=git_env)
    if r.returncode == 1 and not r.stdout:
        return []
    if r.returncode or not r.stdout.endswith(b'\0'):
        raise GitError('git settings could not be read')
    return r.stdout[:-1].split(b'\0')


def config(repo, key, *kind, git_env=None):
    """Every value of a Git setting, or [] when it is unset."""
    try:
        return [value.decode('utf-8') for value in config_records(repo, *kind, '--get-all', key, git_env=git_env)]
    except UnicodeError:
        raise GitError('git settings could not be read') from None


# The name before Telonion was Push Gate: its settings (pushgate.*), variables ($PUSHGATE_*), and files
# (~/.config/pushgate/, info/pushgate-words) are still read wherever the new ones are not set, so nothing it set up
# stops being read. `telonion install` moves a repository's own over to the new names.
OLD = 'pushgate'


def setting(repo, name, *kind, both=False, git_env=None):
    """The setting telonion.<name>, else the old pushgate.<name>: every value, [] when neither is set. With `both`,
    the values of the two together (for a setting that adds up, such as allowCode)."""
    new = config(repo, f'telonion.{name}', *kind, git_env=git_env)
    if new and not both:
        return new
    return new + config(repo, f'{OLD}.{name}', *kind, git_env=git_env)


def typed_policy(repo, git_env=None):
    """Validate and normalize every boolean policy setting shared by status and inspection."""
    names = ('holdCredits', 'allowRewrite', 'checkCommits', 'transferHook')
    values = {}
    for name in names:
        configured = setting(repo, name, '--type=bool', git_env=git_env)
        values[name] = configured[-1] == 'true' if configured else None
    return values


def env(name, environ=None):
    """$TELONION_<name>, else the old $PUSHGATE_<name>, else None."""
    environ = os.environ if environ is None else environ
    return environ.get(f'TELONION_{name}') or environ.get(f'PUSHGATE_{name}') or None


def _home_config(*parts, exists=os.path.lexists):
    """~/.config/telonion/<parts>, or the old ~/.config/pushgate/<parts> when only that one exists."""
    new = os.path.join(os.path.expanduser('~'), '.config', 'telonion', *parts)
    old = os.path.join(os.path.expanduser('~'), '.config', OLD, *parts)
    return old if not exists(new) and exists(old) else new


# The private word list.

_PRIVATE_KEY_LABEL = r'(?:[A-Z]+ )*PRIVATE KEY-----'
_KEY_BOUNDARY = re.compile(r'-----(BEGIN|END) ' + _PRIVATE_KEY_LABEL)


def _key_line(text, inside):
    """Whether to withhold this line, and whether the following line is inside a key block."""
    withhold = inside
    if 'PRIVATE KEY-----' in text:
        for fence in _KEY_BOUNDARY.finditer(text):
            withhold = True
            inside = fence[1] == 'BEGIN'
    return withhold, inside


def repository_root(repo, git_env=None):
    bare = git(repo, 'rev-parse', '--is-bare-repository', env=git_env).strip() == 'true'
    root = git(repo, 'rev-parse', '--absolute-git-dir' if bare else '--show-toplevel', binary=True, env=git_env)
    return os.fsdecode(root.removesuffix(b'\n'))


def _selected_words(repo, git_env=None, configured=None, environment_root=None):
    """Environment paths start where the reader runs; Git settings start at the selected repository's root."""
    path = env('WORDS', git_env if configured is not None else None)
    if path is not None:
        return os.path.join(environment_root or os.getcwd(), os.path.expanduser(path))
    set_in_git = configured if configured is not None else setting(repo, 'words', '--type=path', git_env=git_env)
    if set_in_git:
        path = os.path.expanduser(set_in_git[-1])
        if os.path.isabs(path):
            return path
        try:
            return os.path.join(repository_root(repo, git_env), path)
        except GitError:
            raise ListError('the repository root for the configured word list could not be read') from None
    return None


def words_path(repo='.', environment_root=None):
    """The explicitly selected main list, or the optional default in the user's config folder."""
    selected = _selected_words(repo, environment_root=environment_root)
    return _home_config('words.txt') if selected is None else selected


def _pattern(text, on_issue=None):
    """Compile privately, retaining the documented literal fallback for an invalid expression."""
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            pattern = re.compile(text, re.I)
        if caught and on_issue is not None:
            on_issue('regex_warning')
        return pattern
    except (re.error, OverflowError, RuntimeError, RecursionError):
        if on_issue is not None:
            on_issue('literal_fallback')
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            return re.compile(re.escape(text), re.I)


class ListError(OSError):
    """A word-list entry could not be read. Report its list and line number, never its contents."""


def _lines(path, watch=None):
    with open(path, encoding='utf-8-sig') as f:
        text = f.read()
        if watch is not None:
            watch(path, os.fstat(f.fileno()))
    if '\0' in text:
        raise UnicodeError('unexpected NUL in word list')
    return text.split('\n')


def _publish_exact(value, where):
    try:
        text = json.loads(value)
    except (ValueError, RecursionError):
        text = None
    if not isinstance(text, str) or not text or any(c in text for c in '\r\n\0'):
        raise ListError(f'{where}: publish-exact needs one nonempty line as a JSON string')
    return text


class Words:
    """A private word list: one pattern a line, `allow: <pattern>` for text that may appear though it holds a word,
    `include: <path>` for another list read as part of this one, and # for notes. `paths` are the lists it was read
    from; `included` counts what the files they include gave: (files, patterns, allow lines)."""

    def __init__(self, path, words, allows, paths=None, included=(0, 0, 0), publish_exact=()):
        self.path, self.words, self.allows, self.paths = path, words, allows, paths or [path]
        self.included = included
        self.publish_exact = frozenset(publish_exact)

    @classmethod
    def read(cls, path, label=None, *, repository=False, on_pattern=None, watch=None, on_issue=None):
        """The list at `path` with the files it includes, or None when no file is there. A list that is there and
        cannot be read raises OSError, and so does an include whose file is not there or cannot be read (ListError):
        no part of a list that exists is skipped.

        An include's path starts from ~ or from the folder of the list that names it. An included file is read under
        the same rules, its own includes too, and once however many lines name it. The native viewer's optional
        on_pattern receives each pattern as written, with private key blocks masked, never other directives."""
        if watch is not None:
            watch(path)
        try:
            lines = _lines(path, watch)
        except FileNotFoundError:
            return None
        except UnicodeError:
            raise ListError(f'{label or "word list"}: expected UTF-8 text') from None
        words, allows, seen, given = [], [], {os.path.realpath(path)}, [0, 0]    # given: by included files
        active = set(seen)
        publish_exact = set()

        def take(lines, folder, at, depth):
            inside_key = False  # track physical lines separately in each list, including comments

            def add_pattern(target, text):
                issue = (lambda code: on_issue(code, at(n))) if on_issue is not None else None
                target.append(_pattern(text, issue))
                if on_pattern is not None:
                    on_pattern('permitted' if target is allows else 'blocked', '[credential]' if key_line else text)

            for n, line in enumerate(lines, 1):
                if on_pattern is not None:
                    key_line, inside_key = _key_line(line, inside_key)
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                prefix, colon, value = line.partition(':')
                directive = prefix.lower() if colon else ''
                if directive == 'allow':
                    if value.strip():
                        add_pattern(allows, value.strip())
                        if depth:
                            given[1] += 1
                elif directive == 'include':
                    include(value.strip(), folder, at(n), depth + 1)
                elif directive == 'publish-exact':
                    if not repository:
                        raise ListError(f'{at(n)}: publish-exact belongs in a repository word list')
                    text = _publish_exact(value, at(n))
                    if depth and text not in publish_exact:
                        given[1] += 1
                    publish_exact.add(text)
                else:
                    add_pattern(words, line)
                    if depth:
                        given[0] += 1

        def include(name, folder, where, depth):
            if not name:
                raise ListError(f'{where}: an include that names no file')
            file = os.path.join(folder, os.path.expanduser(name))
            if watch is not None:
                watch(file)
            real = os.path.realpath(file)
            if real in seen:                         # read already: once is enough, and a loop ends here
                if on_issue is not None:
                    on_issue('include_cycle' if real in active else 'duplicate_include', where)
                return
            try:
                lines = _lines(file, watch)
            except FileNotFoundError:
                raise ListError(f'{where}: the file it includes is not there') from None
            except UnicodeError:
                raise ListError(f'{where}: the file it includes is not UTF-8 text') from None
            except OSError as e:
                raise ListError(f'{where}: the file it includes could not be read '
                                f'({e.strerror or type(e).__name__})') from None
            seen.add(real)
            active.add(real)
            take(lines, os.path.dirname(file), lambda m: f'{where}, line {m} of the file it includes', depth)
            active.remove(real)

        top = label or short_path(os.path.abspath(path))
        take(lines, os.path.dirname(os.path.abspath(path)), lambda n: f'{top} line {n}', 0)
        return cls(path, words, allows, included=(len(seen) - 1, given[0], given[1]), publish_exact=publish_exact)

    def joined(self, other):
        """This list and `other` read as one: the words of both, and the allow lines of both."""
        return Words(self.path, self.words + other.words, self.allows + other.allows, self.paths + other.paths,
                     tuple(a + b for a, b in zip(self.included, other.included)), self.publish_exact | other.publish_exact)

    def spans(self, text):
        """Where the list's words are in `text`, leaving out text an allow pattern covers: [(start, end)]."""
        blocked = [m.span() for pattern in self.words for m in pattern.finditer(text) if m.end() > m.start()]
        if not blocked or not self.allows:
            return blocked
        allowed = iter(sorted(m.span() for pattern in self.allows for m in pattern.finditer(text)))
        interval = next(allowed, None)
        result, furthest = [], 0
        for start, end in sorted(blocked):
            while interval is not None and interval[0] <= start:
                furthest = max(furthest, interval[1])
                interval = next(allowed, None)
            if furthest < end:
                result.append((start, end))
        return result


def own_words_path(repo='.'):
    """A repository's own list, among git's own files and so never committed: <git common dir>/info/telonion-words,
    shared by the repository's worktrees. Its patterns add to the main list, and its allow lines apply to this
    repository alone. The old name, info/pushgate-words, when only that one exists (`telonion install` moves it).
    None outside a repository."""
    if not repo or not os.path.isdir(repo):
        return None
    r = subprocess.run(['git', '-C', repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if r.returncode or not r.stdout.strip():
        return None
    return _own_list(r.stdout.removesuffix('\n'))


def _own_list(common, exists=os.path.lexists):
    info = os.path.join(common, 'info')
    new, old = os.path.join(info, 'telonion-words'), os.path.join(info, f'{OLD}-words')
    return old if not exists(new) and exists(old) else new


def read_words(repo='.', *, common=None, git_env=None, on_pattern=None, require_repo=True,
               configured=None, required=None, watch=None, environment_root=None, on_issue=None):
    """The main list (words_path) and the repository's own (own_words_path), read as one, or None when neither
    exists. Directory inspection supplies the captured Git settings and observes each candidate path and opened
    file. A list that exists and cannot be read raises OSError: a list that exists is never skipped."""
    exists = watch or os.path.lexists
    selected = _selected_words(repo, git_env, configured, environment_root)
    path = selected if selected is not None else _home_config('words.txt', exists=exists)
    main = Words.read(path, 'main word list', on_pattern=on_pattern, watch=watch, on_issue=on_issue)
    if main is None and (selected is not None or os.path.lexists(path)):
        raise ListError('the configured word list is missing')
    if common is None and require_repo:
        try:
            common = os.fsdecode(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir',
                                     binary=True, env=git_env).removesuffix(b'\n'))
        except GitError:
            raise ListError('the repository word-list location could not be read') from None
        if not common:
            raise ListError('the repository word-list location could not be read')
    own_path = _own_list(common, exists) if common is not None else own_words_path(repo)
    own = (Words.read(own_path, 'repository word list', repository=True, on_pattern=on_pattern, watch=watch,
                      on_issue=on_issue) if own_path else None)
    if own is None and own_path and os.path.lexists(own_path):
        raise ListError("the repository's word list could not be read")
    if required is None:
        required = set(config(repo, 'telonion.requiredWordList', git_env=git_env))
    if required - {'main', 'repository'}:
        raise ListError('invalid required word-list setting')
    sources = {'main': main, 'repository': own}
    for name, source in sources.items():
        if name in required and source is None:
            raise ListError(f'the required {name} word list is missing')
    if required and not any(sources[name].words for name in required):
        raise ListError('the required word lists contain no private-word patterns')
    if main is None or own is None:
        return main or own
    return main.joined(own)


# Credentials.

CREDENTIALS = [(what, re.compile(p, flags)) for what, p, flags in (   # fixed prefixes, so few false alarms
    ('a GitHub token', r'\bgh[pousr]_[A-Za-z0-9]{36,}', 0),
    ('a GitHub token', r'\bgithub_pat_[A-Za-z0-9_]{60,}', 0),
    ('an AWS access key id', r'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b', 0),
    ('a private key', r'-----BEGIN ' + _PRIVATE_KEY_LABEL, 0),
    ('a Slack token', r'\bxox[abposr]-[A-Za-z0-9-]{10,}', 0),
    ('a Slack webhook', r'https://hooks\.slack\.com/services/T[A-Za-z0-9/]+', 0),
    ('an Anthropic API key', r'\bsk-ant-[A-Za-z0-9_-]{20,}', 0),
    ('an OpenAI API key', r'\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}', 0),
    ('a Google API key', r'\bAIza[0-9A-Za-z_-]{35}\b', 0),
    ('a Stripe live key', r'\b[rs]k_live_[0-9A-Za-z]{24,}', 0),
    ('an npm token', r'\bnpm_[A-Za-z0-9]{36}\b', 0),
    ('a Hugging Face token', r'\bhf_[A-Za-z0-9]{34,}\b', 0),
)]

# An assignment is a candidate only when its complete name has a secret component. Splitting snake, kebab, dotted,
# and capitalized or compact uppercase compound names catches client_secret, DB_PASSWORD, AWS_SECRET_ACCESS_KEY,
# clientSecret, and CLIENTSECRET without treating ordinary words such as secretive or tokenizer as credentials.
# Read the name first. A non-secret outer name must not consume an assignment nested in its value.
_ASSIGNMENT = re.compile(r'''
    (?<![A-Za-z0-9_.-])
    (?:export\s+)?
    (?P<quote>["\']?)(?:--)?(?P<name>[A-Za-z][A-Za-z0-9_.-]*)(?P=quote)
    \s*[:=]\s*
''', re.I | re.X)
_MIN_LITERAL = 12
_VALUE = re.compile(r''' "[^"\s]+" | '[^'\s]+' | [^"'\s,;&(]+ (?=$|[\s,;&}\#"']) ''', re.X)
_REFERENCE = re.compile(r'\$[A-Za-z_]\w*|\$?\{[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*\}', re.ASCII)
_FILE_PATH = re.compile(r'''
      (?: \.{1,2}[/\\] | ~[/\\] | [A-Za-z]:[/\\] | \\\\ ) (?:[\w.-]+[/\\])*[\w.-]+
    | / (?:[\w.-]+/)+[\w.-]+
    | (?: / | (?:[\w.-]+[/\\])+ ) [\w.-]+\.[A-Za-z][A-Za-z0-9]*
''', re.X)

_SECRET_PARTS = frozenset(('password', 'passwd', 'secret', 'token', 'apikey'))
_COMPACT_SECRET = re.compile(r'(?:password|passwd|secret(?:key|accesskey)?|token|apikey)$')
_COMPACT_PASSWORD = re.compile(r'(?:password|passwd)$')


def _name_parts(name):
    name = re.sub(r'(?<=[a-z0-9])(?=[A-Z])', '_', name)
    return [part for part in re.split(r'[^a-z0-9]+', name.lower()) if part]


def _secret_name(name):
    parts = _name_parts(name)
    return (bool(_SECRET_PARTS.intersection(parts))
            or any(parts[n:n + 2] == ['api', 'key'] for n in range(len(parts) - 1))
            or bool(_COMPACT_SECRET.search(''.join(parts))))


def _password_name(name):
    parts = _name_parts(name)
    return bool({'password', 'passwd'}.intersection(parts)) or bool(_COMPACT_PASSWORD.search(''.join(parts)))


def _assignment_value(text, start):
    """Return the value without quotes and the end of its span in the original text."""
    match = _VALUE.match(text, start)
    if not match:
        return '', start
    value = match.group()
    if value[0] in ('"', "'"):
        return value[1:-1], match.end()
    # Keep the braces of substitutions. An unpaired closing brace belongs to the enclosing record.
    depth = 0
    for brace in re.finditer('[{}]', value):
        if brace[0] == '{':
            depth += 1
        elif depth:
            depth -= 1
        else:
            return value[:brace.start()], start + brace.start()
    return value, match.end()


def _assignment_spans(text):
    end = 0
    for key in _ASSIGNMENT.finditer(text):
        name = key['name']
        if key.start() < end or not _secret_name(name):
            continue
        value, stop = _assignment_value(text, key.end())
        remainder = _REFERENCE.sub('', value)
        if len(value) < _MIN_LITERAL or not remainder.strip(' \t[()]}. ,;:'):
            continue
        if not _password_name(name):
            if not any(c.isdigit() for c in value) or _FILE_PATH.fullmatch(_REFERENCE.sub('name', value)):
                continue
        end = stop
        yield key.start(), end


KEY_FILES = re.compile(r'(?:^|/)(?:\.env(?:\.[^/]*)?|id_(?:rsa|dsa|ecdsa|ed25519)|credentials(?:\.json)?|\.netrc|\.pypirc|'
                       r'[^/]*\.(?:pem|p12|pfx|key|keystore|jks|mobileprovision))$', re.I)
KEY_FILES_OK = re.compile(r'\.env\.(?:example|sample|template)$')
RUNS_CODE = re.compile(r'(?:^|/)(?:\.github/(?:workflows|actions)/.*|action\.ya?ml|package\.json|\.npmrc|setup\.py|'
                       r'setup\.cfg|pyproject\.toml|Makefile|\.gitlab-ci\.yml|\.circleci/.*)$')


def key_file(path):
    return KEY_FILES.search(path) and not KEY_FILES_OK.search(path)


def unapproved_code(path, allowed):
    return allowed is not None and RUNS_CODE.search(path) and not any(fnmatch.fnmatchcase(path, a) for a in allowed)


def credential_spans(text):
    """The credentials in `text`: (what the first one is, [(start, end)]), or (None, [])."""
    # Every fixed-format credential is longer too. Most spans between binary bytes are only a few characters.
    if len(text) < _MIN_LITERAL:
        return None, []
    what, spans = None, []
    for name, p in CREDENTIALS:
        for m in p.finditer(text):
            what = what or name
            spans.append(m.span())
    if '=' in text or ':' in text:
        for span in _assignment_spans(text):
            what = what or 'a literal given to a secret name'
            spans.append(span)
    return what, spans


# Masking: everything printed goes through cleaner().

def mask(text, spans):
    """Replace (start, end, label) spans with [label], merging overlaps. Withhold key-boundary fields in full."""
    # Serialized keys can share a field with either boundary. No part of that field is a safe excerpt.
    if 'PRIVATE KEY-----' in text and _KEY_BOUNDARY.search(text):
        return '[credential]'
    if not spans:
        return text
    merged = []
    for s, e, label in sorted(spans):
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e, label])
    out, at = [], 0
    for s, e, label in merged:
        out += [text[at:s], f'[{label}]']
        at = e
    return ''.join(out) + text[at:]


_NONSPACE = re.compile(r'\S+')
_SCHEME = re.compile(r'[a-zA-Z][a-zA-Z0-9+.-]*://')
_SCP = re.compile(r'[^\s/@:]+@[^\s/:]+:')


def _addresses(text):
    """Address spans in one pass over nonspace fields; skip fields that cannot contain one."""
    if '://' not in text and '@' not in text:
        return
    for match in _NONSPACE.finditer(text):
        token = match.group()
        if '://' in token and _SCHEME.match(token) or '@' in token and _SCP.match(token):
            yield match.span()


def cleaner(words):
    """A function that masks every word of `words` (a Words, or None) and every credential in a text."""
    def clean(text):
        spans = [(s, e, 'private') for s, e in (words.spans(text) if words else [])]
        spans += [(s, e, 'credential') for s, e in credential_spans(text)[1]]
        spans += [(start, end, 'address') for start, end in _addresses(text)]
        masked = mask(text, spans)
        return ''.join(c if c.isprintable() else ascii(c)[1:-1] for c in masked)
    return clean


def _excerpt(text):
    text = text.strip()
    return text if len(text) <= EXCERPT else text[:EXCERPT - 3] + '...'


# What a push sends.

OBJECT_ID = re.compile(r'[0-9a-f]{40}(?:[0-9a-f]{24})?$')
_RAW_OID = re.compile(OBJECT_ID.pattern.encode('ascii'))
_HUNK = re.compile(r'@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')


def _unquote(path):
    """A file name as git prints it: in double quotes, with C escapes, when it holds a quote, a backslash, or a control
    character (core.quotePath=false leaves other characters as they are)."""
    if not (path.startswith('"') and path.endswith('"')):
        return path
    esc = dict(n='\n', t='\t', a='\a', b='\b', f='\f', r='\r', v='\v')
    return re.sub(r'\\([0-7]{3}|.)', lambda m: chr(int(m.group(1), 8)) if len(m.group(1)) == 3
                  else esc.get(m.group(1), m.group(1)), path[1:-1])


def present(repo, objects):
    """The commits and tags among `objects` that this repository holds: what rev-list can stop at."""
    objects = [o for o in dict.fromkeys(objects) if o and o != ZERO]
    if not objects:
        return []
    out = git(repo, 'cat-file', '--batch-check=%(objectname) %(objecttype)', stdin=''.join(o + '\n' for o in objects))
    return [line.split()[0] for line in out.split('\n') if line.endswith((' commit', ' tag'))]


def _shallow_boundaries(repo):
    """Object IDs at which this checkout's local history stops, without fetching anything."""
    answer = git(repo, 'rev-parse', '--is-shallow-repository', '--git-path', 'shallow').splitlines()
    if len(answer) != 2:
        raise GitError('the repository history boundaries could not be read')
    if answer[0] == 'false':
        return set()
    if answer[0] != 'true':
        raise GitError('the repository history boundaries could not be read')
    path = answer[1] if os.path.isabs(answer[1]) else os.path.join(repo, answer[1])
    try:
        with open(path, encoding='ascii') as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        raise GitError('the repository history boundaries could not be read') from None
    if not all(OBJECT_ID.fullmatch(line) for line in lines):
        raise GitError('the repository history boundaries could not be read')
    return set(lines)


def commits(repo, tips, stop=()):
    """The commits reachable from `tips` and from none of `stop`, oldest first."""
    tips = [t for t in tips if t and t != ZERO]
    if not tips:
        return []
    stops = present(repo, stop)
    spec = ''.join(t + '\n' for t in tips) + ''.join('^' + s + '\n' for s in stops)
    result = git(repo, 'rev-list', '--reverse', '--stdin', stdin=spec).split()
    if _shallow_boundaries(repo).intersection(result):
        raise GitError('the requested history reaches a shallow checkout boundary')
    return result


def fetched(repo, remote):
    """What this checkout last fetched from `remote`: the object each of its remote-tracking refs names."""
    return git(repo, 'for-each-ref', '--format=%(objectname)', f'refs/remotes/{remote}/').split()


def endpoint_location(repo, url, git_env=None):
    """The literal transport address, or Git's local path resolved at the worktree root."""
    if not url or '\n' in url or '\r' in url:
        raise GitError('the push endpoint could not be identified')
    if ':' not in url.split('/')[0]:
        url = os.path.expanduser(url)
        if url.startswith('~'):
            raise GitError('the push endpoint could not be identified')
        if not os.path.isabs(url):
            url = os.path.join(repository_root(repo, git_env), url)
        return os.path.realpath(url)
    return url


def _listing_matches(repo, url, resolved):
    address, newline, extra = resolved.partition(b'\n')
    if not address or not newline or extra or b'\r' in address:
        return False
    location = os.fsdecode(address)
    if location == url:
        return True
    try:
        return endpoint_location(repo, location) == endpoint_location(repo, url)
    except GitError:
        return False


def advertised(repo, url, timeout=60):
    """List only refs Git attributes to the negotiated receiver, including peeled tags."""
    location = endpoint_location(repo, url)
    branch = git(repo, 'branch', '--show-current', binary=True).removesuffix(b'\n')
    if branch:
        remote = 'telonion-' + secrets.token_hex(16)
        options = ['-c', f'branch.{os.fsdecode(branch)}.remote={remote}']
    else:
        remote = 'origin'
        options = ['-c', 'remote.origin.url=']
    options.extend(['-c', f'remote.{remote}.url={location}'])
    env = dict(os.environ, LC_ALL='C', GIT_TERMINAL_PROMPT='0')
    # An implicit remote makes ls-remote identify the source of this very advertisement on stderr.
    # The preliminary resolution avoids contacting a known different endpoint.
    resolved = git(repo, *options, 'ls-remote', '--get-url', env=env, binary=True, timeout=timeout)
    if not _listing_matches(repo, location, resolved):
        raise GitError('the remote listing did not identify the push endpoint')
    out, source = git(repo, *options, 'ls-remote', '--no-quiet', env=env, binary=True, timeout=timeout,
                      with_stderr=True)
    if source != b'From ' + resolved:
        raise GitError('the remote listing did not identify the push endpoint')
    refs = []
    lines = out.split(b'\n')
    if lines.pop():
        raise GitError('the remote ref listing was incomplete')
    for line in lines:
        name, separator, ref = line.partition(b'\t')
        oid = os.fsdecode(name)
        if not separator or not ref or not OBJECT_ID.fullmatch(oid):
            raise GitError('the remote ref listing was incomplete')
        refs.append(oid)
    return refs


class _Reading:
    """What a reading finds, each hit once, with its place and its text masked. New files that run code on a host or
    on install are looked for only when `allow_code` is given (the paths a repository allows), as for a push."""

    def __init__(self, words, allow_code=None, credit_check=None, collect=True, finding_limit=None):
        self.words, self.clean, self.seen = words, cleaner(words), set()
        self.clean_path = lru_cache(maxsize=1)(self.clean)
        self.allow_code = None if allow_code is None else list(allow_code)
        self.credit_check, self.collect = credit_check, collect
        self.finding_limit = None if finding_limit is None else max(1, finding_limit)
        self.truncated = set()
        self.credits = []
        self.private, self.credentials, self.code = [], [], []
        self.counts = dict(private_word=0, credential=0, code_file=0, credit_line=0)

    def _stop_at_limit(self):
        """Called once everything found in one line or name is recorded, so that reaching one kind's limit never hides
        another kind found with it."""
        if self.finding_limit is None:
            return
        reached = {kind for kind, name in (('private', 'private_word'), ('credential', 'credential'),
                                           ('code', 'code_file')) if self.counts[name] >= self.finding_limit}
        if reached:
            self.truncated |= reached
            raise FindingLimit(self.finish())

    def look(self, where, text, key, *, withhold=False):
        if self._record(where, text, key, withhold):
            self._stop_at_limit()

    def _record(self, where, text, key, withhold=False):
        """Record what a line holds. True when it held anything new."""
        private = self.words is not None and ('p', key) not in self.seen and self.words.spans(text)
        what = credential_spans(text)[0]
        credential = what and ('c', key) not in self.seen
        if not (private or credential):
            return False
        where = self.clean(where)
        excerpt = '[credential]' if withhold else _excerpt(self.clean(text))
        if private:
            self.seen.add(('p', key))
            self.counts['private_word'] += 1
            if self.collect:
                self.private.append((where, excerpt))
        if credential:
            self.seen.add(('c', key))
            self.counts['credential'] += 1
            if self.collect:
                self.credentials.append((where, what, excerpt))
        return True

    def look_name(self, where, name):
        """A file that is added or renamed: its name, and what the name says it holds or does."""
        self._record(where, name, ('name', name))
        if key_file(name) and ('k', name) not in self.seen:
            self.seen.add(('k', name))
            self.counts['credential'] += 1
            if self.collect:
                self.credentials.append((self.clean(where), 'a file that holds keys by its name',
                                         _excerpt(self.clean(name))))
        if unapproved_code(name, self.allow_code) and ('r', name) not in self.seen:
            self.seen.add(('r', name))
            self.counts['code_file'] += 1
            if self.collect:
                self.code.append((self.clean(where), _excerpt(self.clean(name))))
        self._stop_at_limit()

    def look_message(self, where, body, key):
        # Credit lines are recorded first, so that another kind's limit in this message does not hide them.
        overflow = False
        if self.credit_check is not None:
            found = self.credit_check(body, f'{self.clean(where)} message')
            overflow = (self.finding_limit is not None
                        and self.counts['credit_line'] + len(found) >= self.finding_limit)
            if overflow:
                found = found[:self.finding_limit - self.counts['credit_line']]
                self.truncated.add('credit')
            self.counts['credit_line'] += len(found)
            if self.collect:
                self.credits.extend(found)
        inside_key = False
        for line in body.split('\n'):
            withhold, inside_key = _key_line(line, inside_key)
            self.look(where, line, (*key, line), withhold=withhold)
        if overflow:
            raise FindingLimit(self.finish())


def _walk(patch, on_line, on_name):
    """Call on_line(sha, path, number, text, withhold) for additions, and on_name(sha, path) for adds and renames.
    Withhold excerpts inside observed key blocks. Return commits with edited renames, in order."""
    sha, path, n, old, new = '', '', 0, 0, 0
    edited_renames = {}
    inside_key = False
    # Git frames the patch with LF. A carriage return inside an added line is part of that same record.
    records = io.BytesIO(patch) if isinstance(patch, (bytes, bytearray, memoryview)) else patch
    for raw in records:
        line = raw.removesuffix(b'\n').removesuffix(b'\r').decode('utf-8', 'replace')
        if old > 0 or new > 0:                     # inside a hunk, whose header counts its lines: none is a header
            if line.startswith('+'):
                new -= 1
                text = line[1:]
                withhold, inside_key = _key_line(text, inside_key)
                on_line(sha, path, n, text, withhold)
                n += 1
            elif line.startswith('-'):
                old -= 1
            elif line.startswith(' '):
                old, new, n = old - 1, new - 1, n + 1
                _, inside_key = _key_line(line[1:], inside_key)
            continue
        if OBJECT_ID.fullmatch(line):              # the commit whose diff follows (a merge's comes once a parent)
            sha = line
        elif line.startswith(':') and '\t' in line:   # a raw line: the status, then the file names
            f = line.split('\t')
            fields = f[0].split()
            status = fields[-1][:1]
            if status in ('A', 'R'):
                on_name(sha, _unquote(f[-1]))
                if status == 'R' and fields[2] != fields[3]:
                    edited_renames[sha] = None
        elif line.startswith('+++ '):
            p = _unquote(line[4:].rstrip('\t'))
            path = p[2:] if p.startswith('b/') else p
            inside_key = False
        else:
            m = _HUNK.match(line)
            if m:
                old, n, new = int(m.group(1) or 1), int(m.group(2)), int(m.group(3) or 1)
    return list(edited_renames)


_PATCH = ('--unified=0', '--no-color', '--no-ext-diff', '--no-textconv', '--ignore-submodules=none',
          '--src-prefix=a/', '--dst-prefix=b/')


def _feed(process, data):
    """Write Git's request while its response is consumed, without buffering either side."""
    if data is None:
        return None
    def write():
        try:
            with process.stdin:
                process.stdin.write(data)
        except (BrokenPipeError, OSError):
            pass
    worker = threading.Thread(target=write, daemon=True)
    worker.start()
    return worker


def _read_patch(repo, diff, on_line, on_name, feed=None):
    args = ['git', '--no-replace-objects', '-C', repo, '-c', 'core.quotePath=false', *diff, '-r', '-M',
            '--patch-with-raw', '--no-abbrev', *_PATCH, '--']
    process = subprocess.Popen(args, stdin=subprocess.PIPE if feed is not None else subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    worker = _feed(process, feed)
    try:
        with process.stdout:
            renamed = _walk(process.stdout, on_line, on_name)
        if process.wait():
            raise GitError('the Git patch could not be read')
    except BaseException:
        if process.poll() is None:
            process.kill()
        process.wait()
        raise
    finally:
        if worker is not None:
            worker.join()
    return renamed


OPAQUE_NAME = re.compile(r'\.(?:pdf|docx?|xlsx?|pptx?|od[pts]|zip|gz|7z|png|jpe?g|gif|webp|mp[34]|wav)$', re.I)
_LFS_VERSIONS = (b'version https://git-lfs.github.com/spec/v1', b'version https://hawser.github.com/spec/v1')


def _cat_file_batch(repo):
    return subprocess.Popen(['git', '--no-replace-objects', '-C', repo, 'cat-file', '--batch'],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def _batch_objects(repo, oids, kind):
    """Stream each requested object by its byte count, checking identity, type, and record boundaries."""
    if not oids:
        return
    request = ''.join(oid + '\n' for oid in oids).encode('ascii')
    process = _cat_file_batch(repo)
    worker = _feed(process, request)
    try:
        with process.stdout as data:
            for oid in oids:
                fields = data.readline(128).split()
                if len(fields) != 3 or fields[:2] != [oid.encode('ascii'), kind.encode('ascii')] or not fields[2].isdigit():
                    raise GitError(f'a {kind} object could not be read')
                size = int(fields[2])
                body = data.read(size)
                if len(body) != size or data.read(1) != b'\n':
                    raise GitError(f'a {kind} object was not read in full')
                yield oid, body
            if data.read(1):
                raise GitError('unexpected data after the requested Git objects')
        if process.wait():
            raise GitError(f'a {kind} object could not be read')
    except BaseException:
        if process.poll() is None:
            process.kill()
        process.wait()
        raise
    finally:
        if worker is not None:
            worker.join()


def commit_records(repo, shas, on_mergetag=None):
    """Let Git format identities and abbreviations. Read the message from the original object, in its encoding."""
    if not shas:
        return
    fmt = '%H%x00%h%x00%an <%ae>%x00%cn <%ce>%x00%e'
    fields = git(repo, 'log', '--stdin', '--no-walk=unsorted', '--no-show-signature', '--encoding=UTF-8', '-z',
                 f'--format={fmt}', stdin=''.join(sha + '\n' for sha in shas)).split('\0')
    if len(fields) != 5 * len(shas) + 1 or fields[-1]:
        raise GitError('the commit headers could not be read')
    for index, (oid, raw) in enumerate(_batch_objects(repo, shas, 'commit')):
        start = index * 5
        full, short, author, committer, encoding = fields[start:start + 5]
        headers, separator, message = raw.partition(b'\n\n')
        if full != oid or not short or not oid.startswith(short) or not separator:
            raise GitError('a commit could not be read')
        try:
            body = message.decode(encoding or 'utf-8', 'replace')
        except (LookupError, ValueError):
            raise GitError('a commit message could not be decoded') from None
        if on_mergetag is not None:
            for index_tag, match in enumerate(re.finditer(rb'^mergetag ([^\n]*(?:\n [^\n]*)*)', headers, re.M), 1):
                text = match[1].replace(b'\n ', b'\n').decode('utf-8', 'replace')
                on_mergetag(f'commit {short} embedded tag {index_tag}', text)
        yield oid, short, author, committer, body.replace('\r\n', '\n').replace('\r', '\n')


def blob_sizes(repo, blobs):
    if not blobs:
        return {}
    blobs = list(blobs)
    sizes = git(repo, 'cat-file', '--batch-check=%(objectname) %(objecttype) %(objectsize)',
                stdin=''.join(oid + '\n' for oid in blobs)).splitlines()
    if len(sizes) != len(blobs):
        raise GitError('the changed file inventory was incomplete')
    result = {}
    for oid, line in zip(blobs, sizes):
        fields = line.split()
        if len(fields) != 3 or fields[:2] != [oid, 'blob'] or not fields[2].isdigit():
            raise GitError('a changed file could not be read')
        result[oid] = int(fields[2])
    return result


def _pointer_ids(repo, sizes):
    small = [oid for oid, size in sizes.items() if min(map(len, _LFS_VERSIONS)) <= size <= 1024]
    return {oid for oid, body in _batch_objects(repo, small, 'blob')
             if body.partition(b'\n')[0].rstrip(b'\r') in _LFS_VERSIONS}


def lfs_pointers(repo, blobs):
    return _pointer_ids(repo, blob_sizes(repo, blobs))


def _binary_blobs(repo, objects, sizes):
    """Git's text classification is a diff choice. Check the full bytes of its remaining text candidates."""
    binary = set()
    if not objects:
        return binary
    with subprocess.Popen(['git', '--no-replace-objects', '-C', repo, 'cat-file', '--batch'], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        with proc.stdin, proc.stdout:
            for oid in objects:
                name = oid.encode('ascii')
                proc.stdin.write(name + b'\n')
                proc.stdin.flush()
                expected = sizes[oid]
                if proc.stdout.readline(128) != name + b' blob ' + str(expected).encode('ascii') + b'\n':
                    raise GitError('a changed file could not be read')
                opaque, size = scan_stream(proc.stdout, length=expected)
                if size != expected or proc.stdout.read(1) != b'\n':
                    raise GitError('a changed file was not read in full')
                if opaque:
                    binary.add(oid)
            proc.stdin.close()
            if proc.stdout.read(1) or proc.wait():
                raise GitError('the changed file inventory was incomplete')
    return binary


def _inspect_blobs(repo, pending, found, inspected=None):
    """Inspect opaque blobs in one length-framed Git process rather than one process per file."""
    if not pending:
        return
    request = ''.join(oid + '\n' for oid in pending).encode('ascii')
    process = subprocess.Popen(['git', '--no-replace-objects', '-C', repo, 'cat-file', '--batch'],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    worker = _feed(process, request)
    try:
        with process.stdout as stream:
            for oid, (expected_size, place, path) in pending.items():
                expected = f'{oid} blob {expected_size}\n'.encode('ascii')
                if stream.readline(128) != expected:
                    raise GitError('a changed file could not be read')
                inside_key = False
                def visit(text, number, intact, place=place, path=path):
                    nonlocal inside_key
                    withhold, inside_key = _key_line(text, inside_key)
                    found.look(f'{place}:{number}', text, ('line', path, text), withhold=withhold)
                _, size = scan_stream(stream, visit, length=expected_size)
                if size != expected_size or stream.read(1) != b'\n':
                    raise GitError('a changed file was not read in full')
                if inspected is not None:
                    inspected(oid)
        if process.wait():
            raise GitError('a changed file could not be read')
    except BaseException:
        if process.poll() is None:
            process.kill()
        process.wait()
        raise
    finally:
        worker.join()


def file_versions(repo, found, *diff, feed=None, rename_commits=(), on_line=None):
    """Changed (path, object) pairs whose contents a line diff cannot inspect. Use Git's binary
    classification, including attributes. Turning off rename detection here gives a new path its own decision."""
    raw = git(repo, *diff, '-r', '--no-renames', '--raw', '--numstat', '--no-abbrev', '--no-ext-diff',
              '--no-textconv', '--ignore-submodules=none', '-z', '--', binary=True, stdin=feed)
    records = iter(raw.split(b'\0'))
    versions, binary, submodules, changed = {}, set(), set(), {}
    commit, inventory_paths = '', set()
    for entry in records:
        if not entry:
            continue
        if entry.startswith(b':'):
            fields = entry.split()
            if (len(fields) != 5 or not all(_RAW_OID.fullmatch(oid) for oid in fields[2:4])
                    or not re.fullmatch(rb'[ACDMRTUXB][0-9]*', fields[4])):
                raise GitError('the changed file inventory was incomplete')
            _, mode, _, object_id, status = fields
            try:
                raw_path = next(records)
            except StopIteration:
                raise GitError('the changed file inventory was incomplete') from None
            path = os.fsdecode(raw_path)
            inventory_paths.add(path)
            if status != b'D':
                key = path, object_id.decode('ascii')
                changed[path] = key
                versions.setdefault(key, commit)
                if mode == b'160000':
                    submodules.add(key)
        elif re.fullmatch(rb'(?:\d+\t\d+|-\t-)\t.*', entry, re.S):
            count, path = entry.split(b'\t', 2)[0:3:2]
            decoded = os.fsdecode(path)
            if decoded not in inventory_paths:
                raise GitError('the changed file inventory was incomplete')
            key = changed.get(decoded)
            if count == b'-' and key is not None:
                binary.add(key)
        elif _RAW_OID.fullmatch(entry):
            commit = entry.decode('ascii')
            changed, inventory_paths = {}, set()
        else:
            raise GitError('the changed file inventory was incomplete')
    sizes = blob_sizes(repo, {oid for path, oid in versions if (path, oid) not in submodules})
    pointers = _pointer_ids(repo, sizes)
    candidates = {oid for path, oid in versions.keys() - binary - submodules if not OPAQUE_NAME.search(path)}
    binary_content = _binary_blobs(repo, candidates - pointers, sizes)
    inspected = set()
    opaque, pending, by_oid = {}, {}, {}
    for key, sha in versions.items():
        path, oid = key
        if oid in pointers:
            kind = 'LFS'
        elif key in submodules:
            kind = 'submodule'
        elif key in binary or oid in binary_content or OPAQUE_NAME.search(path):
            kind = 'file'
        else:
            continue
        safe_path = found.clean(path)
        if kind != 'submodule' and oid not in inspected:
            pending[oid] = (sizes[oid], (sha[:7] + ' ' if sha else '') + safe_path, path)
            inspected.add(oid)
        version = (safe_path, fingerprint(path, oid), sha, kind)
        opaque[key] = version
        by_oid.setdefault(oid, []).append(version)
    found.opaque = []

    def inspected_version(oid):
        found.opaque.extend(by_oid[oid])

    _inspect_blobs(repo, pending, found, inspected_version)
    found.opaque = list(opaque.values())
    if rename_commits:
        rename_feed = ''.join(s + '\n' for s in rename_commits).encode('ascii') if feed is not None else None
        for sha, path, before, after in _binary_renames(repo, diff, rename_feed):
            if (path, after) not in versions:
                raise GitError('a renamed file did not match its inventory')
            if (path, after) in opaque:
                continue
            # Only the old side made this comparison binary. The destination still has a text delta.
            delta = git(repo, 'diff', '--text', '--no-relative', *_PATCH, before, after, '--', binary=True)
            _walk(delta, lambda _sha, _path, n, text, withhold: on_line(sha, path, n, text, withhold), lambda *_: None)
    return list(opaque.values())


def _binary_renames(repo, diff, feed):
    """Edited rename pairs for which Git reports binary numstat instead of a line diff."""
    raw = git(repo, *diff, '-r', '-M', '--diff-filter=R', '--raw', '--numstat', '--no-abbrev', '--no-ext-diff',
              '--no-textconv', '-z', '--', binary=True, stdin=feed)
    records = iter(raw.split(b'\0'))
    commit, pairs = '', {}
    for entry in records:
        if not entry:
            continue
        if _RAW_OID.fullmatch(entry):
            if pairs:
                raise GitError('the renamed file inventory was incomplete')
            commit = entry.decode('ascii')
            continue
        source, destination = next(records, None), next(records, None)
        if not source or not destination:
            raise GitError('a renamed file could not be read')
        if entry.startswith(b':'):
            fields = entry.split()
            if (len(fields) != 5 or not fields[4].startswith(b'R')
                    or not all(_RAW_OID.fullmatch(oid) for oid in fields[2:4])):
                raise GitError('a renamed file could not be read')
            pairs[source, destination] = fields[2:4]
        else:
            pair = pairs.pop((source, destination), None)
            if pair is None or not re.fullmatch(rb'(?:\d+\t\d+|-\t-)\t', entry):
                raise GitError('the renamed file inventory was incomplete')
            before, after = pair
            if entry == b'-\t-\t' and before != after:
                yield commit, os.fsdecode(destination), before.decode('ascii'), after.decode('ascii')
    if pairs:
        raise GitError('the renamed file inventory was incomplete')


def tag_records(repo, tips):
    """Yield each actual tag object's ID, name, tagger, and message through one original-object batch stream."""
    tips = list(tips)
    if not tips:
        return
    try:
        process = _cat_file_batch(repo)
    except OSError:
        raise GitError('git could not be started') from None
    try:
        with process.stdin, process.stdout:
            seen = set()
            for tip in tips:
                oid = tip
                if not OBJECT_ID.fullmatch(oid):   # an offline tip can name a tag also selected by its object ID
                    oid = git(repo, 'rev-parse', '--verify', '--end-of-options', tip).strip()
                if not OBJECT_ID.fullmatch(oid):
                    raise GitError('a tag could not be read')
                while oid not in seen:
                    name = oid.encode('ascii')
                    process.stdin.write(name + b'\n')
                    process.stdin.flush()
                    header = process.stdout.readline(128).split()
                    if (len(header) != 3 or not _RAW_OID.fullmatch(header[0]) or not header[0].startswith(name)
                            or not header[2].isdigit()):
                        raise GitError('a tag could not be read')
                    full = header[0].decode('ascii')
                    kind = header[1]
                    if kind not in (b'commit', b'tag'):
                        raise GitError('the push names an object other than a commit or a tag of a commit')
                    size = int(header[2])
                    raw = None
                    if kind == b'tag':
                        raw = process.stdout.read(size)
                        if len(raw) != size:
                            raise GitError('a tag object was not read in full')
                    else:
                        remaining = size
                        while remaining:
                            chunk = process.stdout.read(min(remaining, 64 * 1024))
                            if not chunk:
                                raise GitError('a tag object was not read in full')
                            remaining -= len(chunk)
                    if process.stdout.read(1) != b'\n':
                        raise GitError('a tag object was not read in full')
                    if full in seen:
                        break
                    seen.add(full)
                    if kind == b'commit':
                        break
                    text = raw.decode('utf-8', 'replace').replace('\r\n', '\n').replace('\r', '\n')
                    headers, _, body = text.partition('\n\n')
                    fields = dict(line.split(' ', 1) for line in headers.splitlines() if ' ' in line)
                    if not OBJECT_ID.fullmatch(fields.get('object', '')) or 'tag' not in fields:
                        raise GitError('a tag could not be read')
                    yield full, fields['tag'], fields.get('tagger', ''), body
                    oid = fields['object']
            process.stdin.close()
            if process.stdout.read(1) or process.wait():
                raise GitError('a tag could not be read')
    except BaseException as error:
        if process.poll() is None:
            process.kill()
        process.wait()
        if isinstance(error, OSError):
            raise GitError('a tag could not be read') from None
        raise


def read_push(repo, tips, stop=(), words=None, allow_code=(), tag_refs=None, ref_names=(), *, credit_check=None,
              advertised_objects=(), collect=True, finding_limit=None):
    """What a push of `tips` makes public beyond the commits under `stop`, read against `words` (a Words, or None when
    there is no list) and the credential formats.

    Each commit is read on its own: the lines it adds (a merge's, against each parent), the names of the files it adds
    or renames, its message, its author and committer, and the tag objects actually proposed. In an offline estimate
    (`tag_refs=None`), include the annotated tags that might follow these commits. `ref_names` are destination refs.
    An exact tag object ID in `advertised_objects` is already on the destination.
    When supplied, `credit_check` reads those same messages and its findings are returned in `credits`.

    -> {commits, lines, files, private: [(where, excerpt)], credentials: [(where, what, excerpt)],
        code: [(where, name)], opaque: [(masked path, version fingerprint, commit, kind)]}. Git errors stop the read."""
    tips = list(tips)
    found, out, names = (_Reading(words, allow_code, credit_check, collect, finding_limit),
                         dict(commits=0, lines=0, files=0), set())
    found.opaque = []

    def result():
        if credit_check is not None:
            out['credits'] = found.credits
        return dict(out, private=found.private, credentials=found.credentials, code=found.code,
                    opaque=found.opaque, finding_counts=found.counts, finding_truncated=sorted(found.truncated))

    found.finish = result

    def added(sha, path, n, text, withhold):
        out['lines'] += 1
        found.look(f'{sha[:7]} {found.clean_path(path)}:{n}', text, ('line', path, text), withhold=withhold)

    def named(sha, name):
        if name not in names:
            names.add(name)
            out['files'] += 1
        found.look_name(f'{sha[:7]} new file', name)

    shas = commits(repo, tips, stop)
    if shas:
        diff = ('diff-tree', '--stdin', '--root', '-m')
        feed = ''.join(s + '\n' for s in shas).encode('ascii')
        renamed = _read_patch(repo, diff, added, named, feed)

        def embedded(where, text):
            found.look_message(where, text, ('mergetag', where))

        for oid, short, author, committer, body in commit_records(repo, shas, embedded):
            out['commits'] += 1
            found.look(f'commit {short} author', author, ('author', author))
            found.look(f'commit {short} committer', committer, ('committer', committer))
            found.look_message(f'commit {short}', body, ('message', oid))
        file_versions(repo, found, *diff, feed=feed, rename_commits=renamed, on_line=added)
    tag_tips = tips + list(tag_refs or ())
    if tag_refs is None and shas:                   # an offline estimate includes tags that might follow these commits
        sent = set(shas)
        fmt = '%(objectname)%09%(*objectname)'
        for line in git(repo, 'for-each-ref', f'--format={fmt}', 'refs/tags').splitlines():
            oid, _, target = line.partition('\t')
            if target in sent:
                tag_tips.append(oid)
    advertised_oids = set(advertised_objects)
    for oid, name, tagger, body in tag_records(repo, tag_tips):
        if oid in advertised_oids:
            continue
        where = f'tag {found.clean(name)}'
        found.look(where, name, ('tag name', oid))
        found.look(f'{where} tagger', tagger, ('tagger', oid))
        found.look_message(where, body, ('tag', oid))
    for ref in ref_names:
        found.look('ref on the remote', ref, ('ref', ref))
    return result()


# What the next commit adds.

_IDENT_DATE = re.compile(r'\s+\d+\s+[-+]\d{4}$')


def _unborn_head(repo):
    """True only when HEAD names a branch ref that does not exist yet."""
    ref = subprocess.run(['git', '--no-replace-objects', '-C', repo, 'symbolic-ref', '-q', 'HEAD'],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if ref.returncode != 0 or not ref.stdout.startswith('refs/'):
        return False
    exists = subprocess.run(['git', '--no-replace-objects', '-C', repo, 'show-ref', '--verify', '--quiet',
                             ref.stdout.strip()], stdin=subprocess.DEVNULL, capture_output=True)
    if exists.returncode not in (0, 1):
        raise GitError('HEAD could not be read')
    return exists.returncode == 1


def read_commit(repo, words=None, staged=True, message=None, collect=True, finding_limit=None):
    """What the next commit adds, read against `words` (a Words, or None when there is no list) and the credential
    formats. With `staged`: the lines the index adds to HEAD (to nothing, before the first commit), the names of the
    files it adds or renames, and the author and committer the commit would carry (git var). With `message`: the
    commit message, every line. A new file that runs code on a host or on install is left to the push.

    -> {lines, files, private: [(where, excerpt)], credentials: [(where, what, excerpt)]}, every text masked.
    GitError when a git command fails: never a clean reading."""
    found, out, names = _Reading(words, collect=collect, finding_limit=finding_limit), dict(lines=0, files=0), set()

    def result():
        return dict(out, private=found.private, credentials=found.credentials,
                    finding_counts=found.counts, finding_truncated=sorted(found.truncated))

    found.finish = result

    def added(sha, path, n, text, withhold):
        out['lines'] += 1
        found.look(f'{found.clean_path(path)}:{n}', text, ('line', path, text), withhold=withhold)

    def named(sha, name):
        if name not in names:
            names.add(name)
            out['files'] += 1
        found.look_name('new file', name)

    if staged:
        try:
            base = git(repo, 'rev-parse', '--verify', '-q', 'HEAD^{commit}').strip()
        except GitError:
            if not _unborn_head(repo):
                raise
            base = git(repo, 'hash-object', '-t', 'tree', '--stdin', stdin='').strip()
        diff = ('diff-index', '--cached', base)
        renamed = _read_patch(repo, diff, added, named)
        file_versions(repo, found, *diff, rename_commits=renamed, on_line=added)
        for who in ('author', 'committer'):
            ident = _IDENT_DATE.sub('', git(repo, 'var', f'GIT_{who.upper()}_IDENT').strip())
            found.look(who, ident, (who, ident))
    if message is not None:
        found.look_message('commit message', message, ('message',))
    return result()
