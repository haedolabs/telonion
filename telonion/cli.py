"""The Telonion command: local checks, approvals, and Git hooks."""
import argparse
import json
import os
import subprocess
import sys

from . import GUI_PORT, NAME, VERSION, count as _count, credits, listed, short_path as _home
from .destinations import (approve_file, approved_files, destination_labels, destination_states, label,
                           set_destination, set_publish_destination)
from .directory import approve_directory_file, incomplete, inspect_directory
from .hook import (HOOKS, LAUNCHER, TRANSFER_HOLD, commit_hook, inspect_push, install, prepush, state, template_off,
                   template_on, template_state, uninstall)
from .preview import live_preview
from . import results
from .scan import (GitError, ListError, Words, cleaner, fetched, own_words_path, read_commit, read_push,
                   read_words, repository_root, setting, typed_policy, words_path)

ABOUT = (f'{NAME} checks Git commits, pushes, and prepared publish directories for private words and credentials. '
         'Destination and file approvals bind a release to what was inspected.')
WORDS_HELP = """The word list: $TELONION_WORDS, else `git config telonion.words`, else ~/.config/telonion/words.txt. One
pattern a line (a regular expression, capitals and small letters alike; a line that is not a valid one is read as plain text),
`allow: <pattern>` for a match that contains the whole blocked span, `include: <path>` for another list read as part of it
(a path from ~, or from the list's own folder; a file it names that is missing or cannot be read stops every push and
commit), and # for notes. Lists use UTF-8. An explicitly selected main list is required; the unconfigured default is optional.
Use telonion.requiredWordList (main or repository, repeatable) to require particular sources for all inspections.
A relative Git setting starts at the worktree root or bare Git directory. A relative environment path starts in the
reader's working directory (Git's hook directory for a live preview or push).
In a repository list, `publish-exact: "text"` permits one complete original line or relative path for directory
private-word checks. Capitalization and whitespace must match. Credential checks and Git checks still apply.
Findings mask private names in locations and private words and credentials in excerpts.
A field containing a private-key boundary is withheld in full.
Telonion was Push Gate: `pushgate` still runs it, and Push Gate's settings, variables, and files are read where the
new ones are not set (telonion install moves a repository's over)."""
TEMPLATE = """# Telonion's private word list. It lives outside every repository, and its lines are never printed.
# One pattern a line: a regular expression, capitals and small letters alike (a line that is not a valid one is read
# as plain text).
# An `allow: <pattern>` match permits a blocked span only if it covers the whole span. A line that starts with # is a note.
# `include: <path>` reads another list as part of this one, under the same rules: a path from ~, or from this file's
# folder. A file it names that is missing or cannot be read stops every push and every commit.
"""
OWN_TEMPLATE = """# This repository's own word list for Telonion. It sits among git's own files, so it is never committed.
# Its patterns add to the main list, and its `allow:` lines apply to this repository alone. It can include other lists.
# `publish-exact: "text"` is for one complete line or relative path in a prepared directory. Use a JSON string.
"""


def _report(r, words, path):
    if words is None:
        print(f'  private words: not read (no word list at {_home(path, cleaner(None))}; telonion words --init makes one)')
    else:
        print(f'  private words: {len(r["private"]) or "none"}')
        for where, text in r['private']:
            print(f'    {where}: {text}')
    print(f'  credentials: {len(r["credentials"]) or "none"}')
    for where, what, text in r['credentials']:
        print(f'    {what}: {where}: {text}')
    if 'code' in r:
        print(f'  new files that run code on a host or on install: {len(r["code"]) or "none"}')
        for where, name in r['code']:
            print(f'    {where}: {name}')
    if 'credits' in r:
        clean = cleaner(words)
        print(f'  credit lines: {len(r["credits"]) or "none"}')
        for where, what in r['credits']:
            print(clean(f'    {where}: {what}'))
    return 1 if r['private'] or r['credentials'] or r.get('code') or r.get('credits') else 0


def _directory_result(record, messages, as_json):
    if as_json:
        print(json.dumps(record))
    else:
        print(f'{NAME}: directory {record["decision"]}; {_count(record["files"], "file")}, '
              f'{record["binary_approved"]} of {record["binary"]} binary files approved')
        if record['tree_digest']:
            print(f'  {record["tree_digest"]}')
        if record['reasons']:
            print('  ' + ', '.join(reason.replace('_', ' ') for reason in record['reasons']))
        for line in messages:
            print(line)
    return {'passed': 0, 'held': 1, 'incomplete': 2}[record['decision']]


def _check_source(a):
    if a.staged:
        return 'staged'
    if a.live:
        return 'preview'
    return 'history'


def _check_error(a, message, code='invalid_arguments'):
    if a.json:
        record = results.incomplete(_check_source(a), code)
        print(json.dumps(record, sort_keys=True))
    else:
        print(message)
    return 2


def cmd_check(a):
    repo = a.C
    if (a.directory is not None or a.destination is not None or a.expect_destination_id is not None
            or a.expect_tree_digest is not None):
        if (a.directory is None or a.destination is None or a.refs or a.follow_tags or a.remote is not None
                or a.message is not None or a.file is not None or a.live or a.staged or a.all):
            return _directory_result(incomplete('invalid_arguments'), [], a.json)
        record, messages = inspect_directory(repo, a.directory, a.destination, save=a.receipt, details=not a.json,
                                             expected_destination=a.expect_destination_id,
                                             expected_tree=a.expect_tree_digest)
        return _directory_result(record, messages, a.json)
    if (a.receipt or a.follow_tags) and not a.live:
        return _check_error(a, '--receipt needs --live or --directory; --follow-tags needs --live')
    if a.staged and a.refs:
        return _check_error(a, '--staged reads what is staged for the next commit: it takes no tip')
    if not a.staged and (a.message is not None or a.file):
        return _check_error(a, '-m and -F go with --staged: a message is read with what the next commit adds')
    if a.live:
        code, lines, records = live_preview(repo, a.remote, a.refs, a.follow_tags, a.receipt, details=True)
        if a.json:
            print(json.dumps(results.combine('preview', [results.from_receipt(record) for record in records]),
                             sort_keys=True))
        else:
            print('\n'.join(lines))
        return code
    if len(a.refs) > 1:
        return _check_error(a, 'an offline check takes one tip')
    path = words_path(repo)
    try:
        words = read_words(repo)
        typed_policy(repo)
    except (ListError, OSError, GitError) as error:
        if a.json:
            return _check_error(a, '', 'policy_unavailable')
        print(str(error) if isinstance(error, ListError) else 'a word list could not be read')
        return 2
    if a.staged:
        message = a.message
        if a.file:
            try:
                with open(a.file, encoding='utf-8', errors='replace') as f:
                    message = f.read()
            except OSError:
                return _check_error(a, 'the message file could not be read', 'message_unavailable')
        try:
            r = read_commit(repo, words, message=message, collect=not a.json)
            if message is not None and credits.on(repo):
                found_credits = credits.in_message(message)
                r['finding_counts']['credit_line'] = len(found_credits)
                if not a.json:
                    r['credits'] = found_credits
        except GitError as e:
            if a.json:
                return _check_error(a, '', 'history_incomplete')
            print(f'nothing read: {e}')
            return 2
        record = results.inspection('staged', r, word_list_available=words is not None)
        if a.json:
            print(json.dumps(record, sort_keys=True))
            return results.exit_code(record)
        print(f'{NAME}: the next commit, as staged: {_count(r["lines"], "added line")} and '
              f'{_count(r["files"], "new file name")}' + (', and its message' if message is not None else ''))
        _report(r, words, path)
        return results.exit_code(record)
    tip = a.refs[0] if a.refs else 'HEAD'
    remote = a.remote or 'origin'
    clean = cleaner(words)
    shown_tip, shown_remote = clean(tip), clean(label(remote))
    try:
        if a.all:
            stop, against = [], f'every commit {shown_tip} reaches'
        else:
            stop = fetched(repo, remote)
            against = (f'what this checkout last fetched from {shown_remote}' if stop
                       else f'every commit {shown_tip} reaches (nothing was fetched from {shown_remote})')
        r = read_push(repo, [tip], stop, words, setting(repo, 'allowCode', both=True),
                      credit_check=credits.in_message if credits.on(repo) else None, collect=not a.json)
    except GitError as e:
        if a.json:
            return _check_error(a, '', 'history_incomplete')
        print(f'nothing read: {e}')
        return 2
    record = results.inspection('history', r, word_list_available=words is not None,
                                receiver_listing='not_used' if a.all else 'last_fetch')
    if a.json:
        print(json.dumps(record, sort_keys=True))
        return results.exit_code(record)
    print(clean(f'{NAME}: offline estimate for {shown_tip}, against {against}: {_count(r["commits"], "commit")}, '
                f'{_count(r["lines"], "added line")}, and {_count(r["files"], "new file name")}'))
    if r['opaque']:
        print(f'  {_count(len(r["opaque"]), "opaque file version")}; readable blob text checked')
    _report(r, words, path)
    return results.exit_code(record)


def cmd_destination(a):
    if a.publish is not None:
        if a.remote is not None or a.release:
            print('--publish takes a publish target, with optional --remove')
            return 2
        set_publish_destination(a.C, a.publish, a.remove)
        print('Publish destination approval withdrawn.' if a.remove else 'Publish destination approved.')
        return 0
    if a.remote is None:
        print('supply a remote name or --publish TARGET')
        return 2
    mode = 'removed' if a.remove else 'release' if a.release else 'allow'
    set_destination(a.C, a.remote, mode)
    print('Destination approval removed.' if a.remove else f'Destination approved ({mode}).')
    return 0


def cmd_approve(a):
    if a.directory is not None or a.destination is not None:
        if a.directory is None or a.destination is None or a.remote is not None or a.at is not None:
            print('directory approval needs --directory DIR, --destination TARGET, and one relative file path')
            return 2
        changed = approve_directory_file(a.C, a.directory, a.destination, a.path, a.remove)
        if a.remove:
            print('File approval withdrawn.' if changed else 'These file bytes had no approval for the publish destination.')
        else:
            print('These file bytes are approved for the publish destination.')
        return 0
    if a.remote is None:
        print('supply a release remote or use --directory and --destination')
        return 2
    approve_file(a.C, a.remote, a.path, 'HEAD' if a.at is None else a.at, remove=a.remove)
    print('File approval withdrawn.' if a.remove else 'This committed file version is approved for the release destination.')
    return 0


def _diagnostics(repo, *, require_repo=False, release=False):
    """Paths and labels may be shown only if all applicable private words are available for masking."""
    try:
        environment_root = repository_root(repo) if release and require_repo else None
        words = read_words(repo, require_repo=require_repo, environment_root=environment_root)
        if release and not (words and words.words):
            raise ListError('the release requires a private-word policy with blocking patterns')
        return cleaner(words), None
    except ListError as e:
        return None, f'word list: {e}'
    except OSError:
        return None, 'word list: a word list could not be read'


def _say(repo, message, fallback, *, path=None):
    clean, problem = _diagnostics(repo)
    if clean and path is not None:
        message = message.format(path=_home(path, clean))
    print(clean(message) if clean else f'{fallback}; {problem}')


def cmd_install(a):
    done, words = install(a.C, update=a.update, pin=a.pin, repair=a.repair)
    _say(a.C, words, 'Hook installation checked' if done else 'Hook installation stopped')
    return 0 if done else 1


def cmd_uninstall(a):
    done, words = uninstall(a.C)
    _say(a.C, words, 'Hook removal checked' if done else 'Hook removal stopped')
    return 0 if done else 1


def _hooks_words(kinds, command, chained=()):
    """Telonion's hooks in a repository or in git's template ({name: kind}), in words: 'the hooks are in place', or
    'the pre-push hook is in place (after the repository's own), no pre-commit or commit-msg hook (telonion install
    puts them in place)'. `chained` names the hooks that run the repository's own first."""
    by = {}
    for n in HOOKS:
        by.setdefault(kinds[n], []).append(n)

    def after(names):
        own = [n for n in names if n in chained]
        if not own:
            return ''
        if len(names) == 1:
            return " (after the repository's own)"
        return f" (after the repository's own {listed(own)} {'hook' if len(own) == 1 else 'hooks'})"

    if by.get('in place') == list(HOOKS):
        return 'the hooks are in place' + after(HOOKS)
    if by.get('none') == list(HOOKS):
        return f'no hooks ({command} writes them)'
    parts = []
    for kind in ('in place', 'out of date', 'not executable', 'command unavailable'):
        if by.get(kind):
            parts.append(f"the {listed(by[kind])} {'hook is' if len(by[kind]) == 1 else 'hooks are'} {kind}"
                         + after(by[kind]))
    other = by.get("another tool's")
    if other:
        parts.append(f"another tool's {listed(other)} {'hook' if len(other) == 1 else 'hooks'}")
    if by.get('none'):
        parts.append(f"no {listed(by['none'], 'or')} hook")
    return f"{', '.join(parts)} ({command} puts them in place" + (", keeping another tool's to run first)" if other
                                                                  else ')')


def _healthy_status(s, problem, rules, release, strict):
    """The strict health contract: required hooks, readable selected policy, and unchanged approved endpoints."""
    if problem or s['path'] is None or not s['verified'] or any(h['chain_missing'] for h in s['hooks'].values()):
        return False
    if release is not None and (rules.get(release) != 'release' or s['transfer']):
        return False
    required = HOOKS if strict and s['commits'] else ('pre-push',)
    if any(s['hooks'][name]['hook'] != 'in place' for name in required):
        return False
    if release is not None:
        return rules.get(release) not in ('endpoint changed', 'endpoint unavailable')
    return not {'endpoint changed', 'endpoint unavailable'}.intersection(rules.values())


def cmd_status(a):
    first_clean = None
    healthy, operational = True, False
    structured = []

    def say(*values):
        if not a.json:
            print(*values)

    for index, repo in enumerate(a.repos or ['.'], 1):
        try:
            s = state(repo)
            if s['path'] is not None:
                typed_policy(repo)
            states = destination_states(repo) if s['path'] is not None else {}
            release_policy = a.release is not None or 'release' in states.values()
            clean, problem = _diagnostics(repo, require_repo=s['path'] is not None, release=release_policy)
        except (GitError, OSError, UnicodeError) as error:
            operational, healthy = True, False
            say(f'repository {index}: {error if isinstance(error, GitError) else "repository settings could not be read"}')
            structured.append(results.status_repository(reasons=('policy_unavailable',), complete=False,
                                                        policy_mode='unread'))
            continue
        if first_clean is None:
            first_clean = clean
        place = clean(repo) if clean else 'repository'
        if clean and place == repo:
            place = _home(os.path.abspath(repo), clean)
        if s['path'] is None:
            say(f'{place}: not a git repository')
            healthy = False
            structured.append(results.status_repository(reasons=('repository_unavailable',), policy_mode='unread',
                                                        word_list_available=clean is not None))
        else:
            try:
                chained = [n for n, h in s['hooks'].items() if h['chained']]
                selected_release = states.get(a.release) if a.release is not None else None
                approval_count = 0
                if selected_release == 'release' or a.release is None and 'release' in states.values():
                    approval_count = len(approved_files(repo))
                repo_healthy = _healthy_status(s, problem, states, a.release, a.strict)
                healthy = repo_healthy and healthy
                deferred = bool(states) or s['transfer']
                hooks = _hooks_words({n: h['hook'] for n, h in s['hooks'].items()}, 'telonion install',
                                     [n for n in chained if n != 'pre-push' or not deferred])
                if states and s['transfer']:
                    hooks += f'; {TRANSFER_HOLD}'
                elif deferred and 'pre-push' in chained:
                    hooks += '; the chained pre-push hook waits for inspection'
                missing = [n for n, h in s['hooks'].items() if h['chain_missing']]
                if missing:
                    hooks += f'; required chained hooks unavailable: {listed(missing)}'
                if s['release']:
                    hooks += (f'; pinned installation {s["release"][:12]}' if s['verified']
                              else '; pinned installation unavailable')
                if a.release is not None and selected_release != 'release':
                    hooks += '; the requested release endpoint is not approved'
                if not s['commits']:
                    hooks += '; the commit check is off here (telonion.checkCommits)'
                remotes = ', '.join(clean(label(n)) if clean else '[remote]' for n in s['remotes'])
                remotes = f'remotes: {remotes}' if remotes else 'no remote'
                sent = (f'; core.hooksPath: {_home(s["hooks_path"], clean) if clean else "[path]"}'
                        if s['hooks_path'] else '')
                own = _own_words(repo, clean) if clean else None
                rules = destination_labels(states, clean) if clean else '[configured]'
                old = f"; under Push Gate's names: {listed(s['old'])} (telonion install moves them)" if s['old'] else ''
                say(f'{place}: {hooks}; {remotes}{sent}' + (f'; its own word list: {clean(own)}' if own else '')
                    + old + (f'; destinations: {rules}' if states else ''))
                codes = set()
                if problem:
                    codes.add('word_list_unavailable')
                if not repo_healthy:
                    if a.release is not None and selected_release != 'release':
                        codes.add('destination_unapproved')
                    if a.release is not None and s['transfer']:
                        codes.add('transfer_unapproved')
                    relevant = ([selected_release] if a.release is not None else list(states.values()))
                    codes.update(value.replace(' ', '_') for value in relevant
                                 if value in ('endpoint changed', 'endpoint unavailable'))
                    required = HOOKS if a.strict and s['commits'] else ('pre-push',)
                    if (not s['verified'] or missing or any(s['hooks'][name]['hook'] != 'in place' for name in required)
                            or not codes):
                        codes.add('hook_unhealthy')
                mode = selected_release or ('release' if 'release' in states.values()
                                            else 'unapproved' if states else 'default')
                health = {name: h['hook'].replace(' ', '_').replace("'s", 's') for name, h in s['hooks'].items()}
                structured.append(results.status_repository(
                    reasons=codes, policy_mode=mode, word_list_available=clean is not None, hook_health=health,
                    destinations=[{'mode': value} for value in states.values()], approved_files=approval_count))
            except (GitError, OSError, UnicodeError) as error:
                operational, healthy = True, False
                say(f'{place}: {error if isinstance(error, GitError) else "repository settings could not be read"}')
                structured.append(results.status_repository(reasons=('policy_unavailable',), complete=False,
                                                            policy_mode='unread'))
                continue
        if problem:
            say(problem)
        elif clean:
            root = repository_root(repo) if release_policy and s['path'] is not None else None
            say(clean(_words_line(words_path(repo, root), clean)))
    say(_template_line(first_clean))
    if a.json:
        print(json.dumps(results.status(structured, operational=operational), sort_keys=True))
    if operational:
        return 2
    return int((a.strict or a.release is not None) and not healthy)


def _template_line(clean):
    t = template_state()
    kinds, where = t['hooks'], _home(t['dir'] or '', clean) if clean else 'configured folder'
    other = [n for n in HOOKS if kinds[n] == "another tool's"]
    if other:
        return (f"new repositories: git's template ({where}) has another tool's {listed(other)} "
                f"{'hook' if len(other) == 1 else 'hooks'}")
    if all(k == 'in place' for k in kinds.values()):
        return f"new repositories: get the hooks from git's template ({where})"
    if all(k == 'none' for k in kinds.values()):
        return "new repositories: no hooks (telonion template puts them in git's template)"
    return f"new repositories: git's template ({where}): {_hooks_words(kinds, 'telonion template')}"


def cmd_template(a):
    done, words = template_off() if a.off else template_on(update=a.update)
    _say('.', words, 'Template checked' if done else 'Template update stopped')
    return 0 if done else 1


def _counts(words):
    """'3 patterns and 1 allow line', and what included files gave: ', 2 patterns of them from 1 included file'."""
    text = f'{_count(len(words.words), "pattern")} and {_count(len(words.allows) + len(words.publish_exact), "allow line")}'
    files, patterns, allows = words.included
    if files:
        text += (f', {_count(patterns, "pattern")}' + (f' and {_count(allows, "allow line")}' if allows else '')
                 + f' of them from {_count(files, "included file")}')
    return text


def _own_words(repo, clean):
    """A repository's own list, counted ('2 patterns and 1 allow line'), or None when it has none."""
    path = own_words_path(repo)
    try:
        words = Words.read(path, 'repository word list', repository=True) if path else None
    except ListError as e:                         # its words name the list and the line
        return str(e)
    except OSError:
        return "the repository's word list could not be read"
    return f'{_home(path, clean)}: {_counts(words)}' if words else None


def _words_line(path, clean):
    try:
        words = Words.read(path, 'main word list')
    except ListError as e:
        return f'word list: {e}'
    except OSError:
        return 'word list: the main word list could not be read'
    if words is None:
        return f'word list: none at {_home(path, clean)} (telonion words --init makes one)'
    return f'word list: {_home(path, clean)}: {_counts(words)} (its lines are never printed)'


def _lint_words(repo):
    warnings_found, failures = [], []

    def issue(code, where):
        warnings_found.append({'code': code, 'location': where})

    try:
        typed_policy(repo)
    except (GitError, OSError, UnicodeError):
        failures.append({'code': 'invalid_policy_setting', 'location': 'repository settings'})
    words = None
    try:
        words = read_words(repo, on_issue=issue)
    except ListError as error:
        failures.append({'code': 'policy_unavailable', 'location': str(error)})
    except (GitError, OSError, UnicodeError):
        failures.append({'code': 'policy_unavailable', 'location': 'selected word lists'})
    counts = dict(patterns=len(words.words) if words else 0, allow_lines=len(words.allows) if words else 0,
                  exact_exceptions=len(words.publish_exact) if words else 0,
                  included_files=words.included[0] if words else 0)
    return dict(version=1, source='words', decision='incomplete' if failures else 'passed',
                warning_count=len(warnings_found), failure_count=len(failures), warnings=warnings_found,
                failures=failures, counts=counts)


def cmd_words(a):
    if a.lint:
        if a.init:
            print('--lint cannot be combined with --init')
            return 2
        record = _lint_words(a.C)
        if a.json:
            print(json.dumps(record, sort_keys=True))
        else:
            print(f'word list lint: {record["warning_count"]} warnings and {record["failure_count"]} failures')
            for severity in ('warnings', 'failures'):
                for issue in record[severity]:
                    print(f'  {severity[:-1]} {issue["code"]}: {issue["location"]}')
        return 2 if record['failure_count'] else 0
    if a.json:
        print('--json goes with --lint')
        return 2
    path = own_words_path(a.C) if a.here else words_path(a.C)
    if a.init:
        if path is None:
            print('not a git repository')
            return 2
        if os.path.exists(path):
            _say(a.C, 'a word list is already at {path}: left as it is', 'A word list already exists', path=path)
            return 1
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(OWN_TEMPLATE if a.here else TEMPLATE)
        _say(a.C, 'word list made at {path}, readable by you alone: add one word or pattern a line',
             'Word list created', path=path)
        return 0
    clean, problem = _diagnostics(a.C)
    if problem:
        print(problem)
        return 0
    print(clean(_words_line(words_path(a.C), clean)))
    own = _own_words(a.C, clean)
    if own:
        print(clean(f"this repository's own: {own}"))
    return 0


def cmd_hook(a):
    if a.kind == 'pre-push':
        refs = sys.stdin.read()
        if a.preview_output:
            result = inspect_push(a.args, refs, os.getcwd(), first=a.first, preview=True)
            with open(a.preview_output, 'a', encoding='utf-8') as f:
                f.write(json.dumps(result) + '\n')
            return result[0]
        save = a.receipt or os.environ.get('TELONION_RECEIPT') == '1'
        code, lines = prepush(a.args, refs, first=a.first, save=save)
    else:
        code, lines = commit_hook(a.kind, a.args, first=a.first)
    for line in lines:
        print(line, file=sys.stderr)
    return code


def cmd_gui(a):
    from .gui import serve
    return serve(a.C, a.port, not a.no_open)


def cmd_extension(a):
    from .extension import extension
    return extension(a.action, a.C, a.port)


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's message may repeat a URL, a ref, or a message supplied on the command line.
        raise _UsageError(self)


# Git's rev-parse --local-env-vars, plus repository-specific namespace, attribute, submodule, and quarantine settings.
_REPOSITORY_ENV = frozenset((
    'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_ATTR_SOURCE', 'GIT_COMMON_DIR', 'GIT_CONFIG', 'GIT_CONFIG_COUNT',
    'GIT_CONFIG_PARAMETERS', 'GIT_DIR', 'GIT_GRAFT_FILE', 'GIT_IMPLICIT_WORK_TREE', 'GIT_INDEX_FILE',
    'GIT_INTERNAL_SUPER_PREFIX', 'GIT_NAMESPACE', 'GIT_NO_REPLACE_OBJECTS', 'GIT_OBJECT_DIRECTORY', 'GIT_PREFIX',
    'GIT_QUARANTINE_PATH', 'GIT_REPLACE_REF_BASE', 'GIT_SHALLOW_FILE', 'GIT_SUPER_PREFIX', 'GIT_WORK_TREE',
))


def _repository_argument(parser):
    parser.add_argument('-C', metavar='DIR', help='select this repository even if the caller supplied another Git directory or index')


def _command_environment(args, env=None):
    selected = getattr(args, 'C', None) is not None or bool(getattr(args, 'repos', None))
    offline = (args.command == 'check' and not args.live and not args.staged and args.directory is None
               and args.destination is None)
    if not selected and not offline:
        return None
    if env is None:
        env = os.environ.copy()
    if selected:
        for key in tuple(env):
            if key in _REPOSITORY_ENV or key.startswith(('GIT_CONFIG_KEY_', 'GIT_CONFIG_VALUE_')):
                del env[key]
    if offline:
        env.update(GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='')
    return env


def _embedded_command(argv, env):
    python = [sys.executable, '-I'] if sys.flags.isolated else [sys.executable]
    if sys.stdout is sys.__stdout__ and sys.stderr is sys.__stderr__:
        return subprocess.run([*python, LAUNCHER, *argv], env=env).returncode

    from concurrent.futures import ThreadPoolExecutor, as_completed

    def forward(pipe, stream):
        with pipe:
            for line in pipe:
                stream.write(line)
                stream.flush()

    # A GUI can report readiness before it exits. Drain both pipes without requiring a file descriptor from the caller.
    stderr = subprocess.STDOUT if sys.stderr is sys.stdout else subprocess.PIPE
    command = [*python, '-X', 'utf8', '-u', LAUNCHER, *argv]
    with subprocess.Popen(command, env=dict(env, PYTHONIOENCODING='utf-8'), stdout=subprocess.PIPE, stderr=stderr,
                          encoding='utf-8') as child, ThreadPoolExecutor(max_workers=2) as pipes:
        jobs = [pipes.submit(forward, child.stdout, sys.stdout)]
        if child.stderr is not None:
            jobs.append(pipes.submit(forward, child.stderr, sys.stderr))
        try:
            for job in as_completed(jobs):
                job.result()
            return child.wait()
        except BaseException:
            child.kill()
            raise


def main(argv, *, standalone=False):
    p = _Parser(prog='telonion', description=ABOUT, epilog=WORDS_HELP)
    p.add_argument('--version', action='version', version=f'{NAME} {VERSION}')
    sub = p.add_subparsers(dest='command', metavar='command')
    c = sub.add_parser('check', help='inspect a prepared directory, a live push, staged changes, or an offline estimate',
                        epilog='Offline estimates do not fetch missing Git objects. '
                               'Git and directory checks inspect readable text within opaque files. '
                               'Credential assignments include --name=value shell options. Whole variable references '
                              'and file paths under token, key, and secret names are distinct from literals. With '
                              'telonion.holdCredits true, commit and tag messages are read for credit lines too.')
    _repository_argument(c)
    c.add_argument('--remote', help='the remote to preview (Git’s default on a live check without refspecs; else origin)')
    how = c.add_mutually_exclusive_group()
    how.add_argument('--live', action='store_true', help='inspect the negotiated refs in a dry run without upload hooks; '
                                                        'read the full history if Git cannot verify the receiver listing')
    how.add_argument('--all', action='store_true', help='read every commit the tip reaches, as before a first push')
    how.add_argument('--staged', action='store_true', help='read what is staged for the next commit, and who it is by, '
                                                           'as the pre-commit hook does')
    how.add_argument('--directory', metavar='DIR', help='inspect this prepared directory, relative to the caller; '
                                                        'check readable spans in binary files too')
    c.add_argument('--destination', metavar='TARGET', help='with --directory: the publish target from the upload settings')
    c.add_argument('--expect-destination-id', metavar='ID', help='with --directory: require the previously approved destination identity')
    c.add_argument('--expect-tree-digest', metavar='DIGEST', help='with --directory: require the previously approved tree-v1 digest')
    c.add_argument('--json', action='store_true', help='one version 1 JSON result; exit 0 passed, 1 held, or 2 incomplete; '
                                                       'directory results retain their tree digest contract')
    said = c.add_mutually_exclusive_group()
    said.add_argument('-m', dest='message', metavar='MESSAGE', help='with --staged: a commit message to read too')
    said.add_argument('-F', dest='file', metavar='FILE', help='with --staged: a commit message to read too, from a file')
    c.add_argument('--receipt', action='store_true', help='save the live or directory decision in Git’s info/telonion-receipts/; '
                                                          'TELONION_RECEIPT=1 also saves receipts for live previews and Git pushes')
    c.add_argument('--follow-tags', action='store_true', help='include the tags Git would send with --follow-tags')
    c.add_argument('refs', nargs='*', metavar='REF', help='one tip for an offline estimate, or Git refspecs with --live')
    c.set_defaults(run=cmd_check)
    g = sub.add_parser('gui', help='view the rules that block or permit content and destinations',
                       description='View the selected repository’s blocked and permitted rules. '
                                   'Reload to read the current policy. On macOS, Reveal terms opens an '
                                   'authenticated native window for private-word patterns and allow: exceptions.')
    _repository_argument(g)
    g.add_argument('--port', type=int, default=GUI_PORT,
                   help='loopback port (default: %(default)s; use 0 to choose a free port)')
    g.add_argument('--no-open', action='store_true', help='print the local address without opening a browser')
    g.set_defaults(run=cmd_gui)
    e = sub.add_parser('extension', help='register the policy view with Local Models Hub or control its local server',
                       description='Register one repository window for the hub dashboard and menu-bar app. '
                                   'Choose Start in the hub to launch the registered window. '
                                   'On macOS, install also adds a login item that starts it at each login, '
                                   'and remove deletes that item.')
    e.add_argument('action', choices=('install', 'remove', 'start', 'stop', 'run'),
                   help='register or unregister the extension, start or stop the selected GUI, '
                        'or run the registered one in the foreground')
    _repository_argument(e)
    e.add_argument('--port', type=int, default=GUI_PORT, help='fixed loopback port (default: %(default)s)')
    e.set_defaults(run=cmd_extension)
    d = sub.add_parser('destination', help='approve a Git push endpoint or a direct publish destination')
    _repository_argument(d)
    d.add_argument('remote', metavar='REMOTE', nargs='?')
    d.add_argument('--publish', metavar='TARGET', help='cloudflare-pages/ACCOUNT/PROJECT/production/BRANCH '
                                                       '(or preview/BRANCH); independent of Git remotes')
    mode = d.add_mutually_exclusive_group()
    mode.add_argument('--release', action='store_true', help='require private-word patterns and approval for each '
                                                            'opaque file version; hold new or updated submodule pointers')
    mode.add_argument('--remove', action='store_true', help='withdraw this approval; unknown destinations remain held')
    d.set_defaults(run=cmd_destination)
    f = sub.add_parser('approve', help='approve one committed Git file or the exact bytes of a binary publish file')
    _repository_argument(f)
    f.add_argument('--at', metavar='REV', help='commit containing the reviewed Git version (default: HEAD)')
    f.add_argument('--directory', metavar='DIR', help='prepared directory containing the reviewed file')
    f.add_argument('--destination', metavar='TARGET', help='with --directory: the publish target; enrollment is required '
                                                           'only when granting approval')
    f.add_argument('--remove', action='store_true', help='withdraw approval for this version at this destination')
    f.add_argument('remote', metavar='REMOTE', nargs='?')
    f.add_argument('path', metavar='PATH', help='file path relative to the repository or prepared directory root')
    f.set_defaults(run=cmd_approve)
    i = sub.add_parser('install', help="install pre-push, pre-commit, and commit-msg, keeping the repository's own hooks")
    _repository_argument(i)
    i.add_argument('--pin', action='store_true', help='select a verified copy of this command outside the working tree; '
                                                      'installs without --pin retain the selected version')
    i.add_argument('--update', action='store_true', help='the pre-push hook in place, and the commit hooks brought up '
                                                         'to date only where the repository has them: no commit check '
                                                         'is added (for moving repositories over to a new version)')
    i.add_argument('--repair', action='store_true', help='rebuild the selected pinned runtime only from source with its exact digest; '
                                                         'preserve the damaged copy and never upgrade')
    i.set_defaults(run=cmd_install)
    u = sub.add_parser('uninstall', help="restore the repository's own hooks; leave a configured core.hooksPath in place")
    _repository_argument(u)
    u.set_defaults(run=cmd_uninstall)
    s = sub.add_parser('status', help='hook health, remote names, destination approvals, and word-list counts')
    s.add_argument('--strict', action='store_true', help='exit 1 for missing required hooks, unreadable selected policy, '
                                                         'a non-repository, or a changed or unavailable approved endpoint')
    s.add_argument('--release', metavar='REMOTE', help='check push readiness for this release endpoint, requiring '
                                                       'private-word patterns, the push hook, and enrolled chains; '
                                                       'a separate upload hook holds the release; exit 1 if unready')
    s.add_argument('--json', action='store_true', help='one version 1 JSON health result, without repository paths or remote names')
    s.add_argument('repos', nargs='*', metavar='DIR', help='use each named repository instead of the inherited checkout')
    s.set_defaults(run=cmd_status)
    t = sub.add_parser('template', help="prepare the hooks for new repositories, preserving other tools' template hooks")
    t.add_argument('--off', action='store_true', help="take them out of git's template again")
    t.add_argument('--update', action='store_true', help='the pre-push hook in place, and the commit hooks brought up '
                                                         "to date only where the template has them")
    t.set_defaults(run=cmd_template)
    w = sub.add_parser('words', help="where the word lists are (the main one and the repository's own), and how many "
                                     "lines each holds, with the files it includes", epilog=WORDS_HELP)
    _repository_argument(w)
    w.add_argument('--init', action='store_true', help='make the word list, readable by you alone')
    w.add_argument('--here', action='store_true', help="with --init: make the repository's own list instead")
    w.add_argument('--lint', action='store_true', help='validate policy, includes, expressions, and typed settings without printing them')
    w.add_argument('--json', action='store_true', help='with --lint: one version 1 JSON validation result')
    w.set_defaults(run=cmd_words)
    h = sub.add_parser('hook', help="what git's hooks run: pre-push (refs on stdin), pre-commit, and commit-msg",
                       epilog="commit-msg checks the whole draft before Git's final cleanup, including comments "
                              "and text below the scissors line. A conclusive interactive hold stops after 30 "
                              "findings of one kind and reports truncated counts.")
    h.add_argument('--as', dest='kind', choices=HOOKS, default='pre-push', help='which hook git runs (default: pre-push)')
    h.add_argument('--first', metavar='HOOK', help="the repository's own hook; push destination and transfer checks take precedence")
    h.add_argument('--preview-output', help=argparse.SUPPRESS)
    h.add_argument('--receipt', action='store_true', help='save the local decision, as with TELONION_RECEIPT=1')
    h.add_argument('args', nargs='*', metavar='ARG', help="what git gives the hook: the remote's name and URL "
                                                         "(pre-push), or the message file (commit-msg)")
    h.set_defaults(run=cmd_hook)
    try:
        a = p.parse_args(argv)
    except _UsageError as e:
        if argv[:1] == ['check'] and '--json' in argv:
            if '--directory' in argv:
                return _directory_result(incomplete('invalid_arguments'), [], True)
            source = 'staged' if '--staged' in argv else 'preview' if '--live' in argv else 'history'
            print(json.dumps(results.incomplete(source), sort_keys=True))
            return 2
        if argv[:1] == ['status'] and '--json' in argv:
            entry = results.status_repository(reasons=('invalid_arguments',), complete=False)
            print(json.dumps(results.status([entry], operational=True), sort_keys=True))
            return 2
        parser = e.args[0]
        parser.print_usage(sys.stderr)
        print(f'{parser.prog}: invalid arguments; see --help', file=sys.stderr)
        return 2
    if not getattr(a, 'run', None):
        p.print_help()
        return 2
    recovery = a.command == 'extension' and a.action == 'stop'
    explicit = [] if recovery else ([a.C] if getattr(a, 'C', None) is not None else [])
    if any(not path or not os.path.isdir(path) for path in explicit):
        if a.command == 'check' and a.json:
            if a.directory is not None:
                return _directory_result(incomplete('invalid_arguments'), [], True)
            return _check_error(a, '', 'repository_unavailable')
        if a.command == 'status' and a.json:
            entry = results.status_repository(reasons=('repository_unavailable',), complete=False)
            print(json.dumps(results.status([entry], operational=True), sort_keys=True))
            return 2
        print(f'{NAME}: the explicitly selected repository is not a directory', file=sys.stderr)
        return 2
    try:
        # The launcher owns its environment. An embedded caller runs a child only when Git needs different settings.
        env = _command_environment(a, os.environ if standalone else None)
        if not standalone and env is not None and env != os.environ:
            return _embedded_command(argv, env)
        if hasattr(a, 'C') and a.C is None:
            a.C = '.'
        return a.run(a)
    except (GitError, ListError) as e:
        if getattr(a, 'json', False):
            if a.command == 'check':
                if a.directory is not None:
                    return _directory_result(incomplete('policy_unavailable'), [], True)
                print(json.dumps(results.incomplete(_check_source(a)), sort_keys=True))
            elif a.command == 'status':
                entry = results.status_repository(reasons=('policy_unavailable',), complete=False,
                                                  policy_mode='unread')
                print(json.dumps(results.status([entry], operational=True), sort_keys=True))
            else:
                print(f'{NAME}: {e}', file=sys.stderr)
        else:
            print(f'{NAME}: {e}', file=sys.stderr)
    except (OSError, UnicodeError):
        if getattr(a, 'json', False) and a.command == 'check':
            if a.directory is not None:
                return _directory_result(incomplete('policy_unavailable'), [], True)
            print(json.dumps(results.incomplete(_check_source(a)), sort_keys=True))
        else:
            print(f'{NAME}: the operation could not be completed', file=sys.stderr)
    return 2
