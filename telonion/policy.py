"""Read the selected repository's policy for the browser and native views."""
from . import count, credits
from .destinations import (PUBLISH_DESTINATION, PUBLISH_FILE, approved_files, destination_states, label,
                           publish_approvals, publish_repository)
from .scan import cleaner, git, read_words, setting


def _git_destinations(repo, env, clean, blocked, permitted):
    states = destination_states(repo, env)
    remotes = set(git(repo, 'remote', env=env).splitlines())
    if not states:
        names = ', '.join(clean(label(name)) for name in sorted(remotes))
        permitted.append('Git destinations have no endpoint restriction.' + (f' Configured: {names}.' if names else ''))
        return
    blocked.append('Unapproved Git destinations and separate LFS uploads.')
    for name in sorted(remotes | set(states)):
        mode = states.get(name, 'not approved')
        display = clean(label(name))
        if mode in ('allow', 'release'):
            kind = 'release destination' if mode == 'release' else 'approved endpoint'
            permitted.append(f'{display} ({kind}).')
        else:
            reason = 'approval withdrawn' if mode == 'removed' else mode
            blocked.append(f'{display} ({reason}).')
    if 'release' in states.values():
        blocked.append('At release destinations: missing private-word patterns, unapproved opaque file versions, '
                       'and new or updated submodule pointers.')
        total = len(approved_files(repo, env))
        if total:
            permitted.append(f'{count(total, "Git file approval")} on record, '
                             'bound to the release endpoint, path, and version.')


def read_policy(repo, *, on_pattern=None):
    common, env = publish_repository(repo)
    words = read_words(repo, common=common, git_env=env, on_pattern=on_pattern)
    clean = cleaner(words)
    blocked = ['Credentials and key files such as .env and *.pem.',
               'Host or install code outside the allowed paths: new files on push, all files in a prepared directory.']
    permitted = []
    if words:
        if words.words:
            blocked.insert(0, f'Text matching {count(len(words.words), "private-word pattern")}.')
        if words.allows:
            permitted.append(f'{count(len(words.allows), "word-list exception")} for matching text.')
        if words.publish_exact:
            permitted.append(f'{count(len(words.publish_exact), "exact directory exception")} for a whole line or path.')
    for pattern in sorted(set(setting(repo, 'allowCode', both=True, git_env=env)) - {''}):
        permitted.append(f'Host or install code: {clean(pattern)}')
    credit_rules = blocked if credits.on(repo, env) else permitted
    credit_rules.append('Credit lines in commit and tag messages.')
    rewrite_rules = permitted if setting(repo, 'allowRewrite', '--type=bool', git_env=env)[-1:] == ['true'] else blocked
    rewrite_rules.append('Branch rewrites and deletions on push.')
    if setting(repo, 'checkCommits', '--type=bool', git_env=env)[-1:] == ['false']:
        permitted.append('Commits without a commit-hook inspection. Push checks still apply.')
    _git_destinations(repo, env, clean, blocked, permitted)
    targets = publish_approvals(repo, PUBLISH_DESTINATION, env)
    files = publish_approvals(repo, PUBLISH_FILE, env)
    if targets:
        blocked.append('Prepared directories with an unapproved destination or binary file.')
        permitted.append(f'{count(len(targets), "publish destination approval")} '
                         'for an exact account, project, environment, and branch.')
        if files:
            permitted.append(f'{count(len(files), "binary file approval")} on record, '
                             'bound to the publish destination, path, and bytes.')
    else:
        blocked.append('All prepared directories: no publish destination is approved.')
    if not permitted:
        permitted.append('No configured exceptions or approvals.')
    return words, clean, blocked, permitted
