"""A repository's approved push endpoints and exact file versions. Neither URLs nor file paths are saved."""
import os
import re

from . import fingerprint
from .scan import GitError, cleaner, config, endpoint_location, git, lfs_pointers, read_words

_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')
_HASH = re.compile(r'[0-9a-f]{64}')


def label(name):
    return name if _NAME.fullmatch(name) else 'the destination'


def endpoint(repo, url, git_env=None):
    # Keep distinct transports, users, ports, queries, and paths distinct. Never render this input.
    return fingerprint(endpoint_location(repo, url, git_env))


def destinations(repo, git_env=None):
    result = {}
    for value in config(repo, 'telonion.destination', '--local', git_env=git_env):
        fields = value.split()
        if (len(fields) != 3 or not _NAME.fullmatch(fields[0]) or fields[1] not in ('allow', 'release', 'removed')
                or not _HASH.fullmatch(fields[2]) or fields[0] in result):
            raise GitError('the destination rules could not be read')
        result[fields[0]] = tuple(fields[1:])
    return result


def named_endpoint(repo, name, git_env=None):
    if not _NAME.fullmatch(name):
        raise GitError('use a configured remote name')
    urls = git(repo, 'remote', 'get-url', '--push', '--all', '--', name, env=git_env).splitlines()
    if len(urls) != 1:
        raise GitError('use a remote with one push URL; give each endpoint its own remote name')
    return endpoint(repo, urls[0], git_env)


def set_destination(repo, name, mode):
    rules = destinations(repo)
    if mode == 'removed':
        if name not in rules:
            raise GitError('no destination rule for this remote')
        key = rules[name][1]
    else:
        key = named_endpoint(repo, name)
    # One locked Git config update. A removed final entry still holds unknown destinations.
    git(repo, 'config', '--local', '--replace-all', 'telonion.destination', f'{name} {mode} {key}',
        '^' + re.escape(name) + '[[:space:]]')


def approve_file(repo, name, path, revision, remove=False):
    rules = destinations(repo)
    if remove:
        if name not in rules:
            raise GitError('no destination rule for this remote')
        key = rules[name][1]
    else:
        key = named_endpoint(repo, name)
        if rules.get(name) != ('release', key):
            raise GitError('approve the release destination first')
    if not path or path.startswith('/') or any(s in ('', '.', '..') for s in path.split('/')):
        raise GitError('use a file path relative to the repository root')
    commit = git(repo, 'rev-parse', '--verify', '--end-of-options', revision + '^{commit}').strip()
    oid = git(repo, 'rev-parse', '--verify', '--end-of-options', f'{commit}:{path}').strip()
    if git(repo, 'cat-file', '-t', oid).strip() != 'blob':
        raise GitError('approval requires a file in that commit')
    if lfs_pointers(repo, [oid]):
        raise GitError('an LFS pointer cannot approve a separate LFS transfer')
    identity = fingerprint(name, key, fingerprint(path, oid))
    if remove:
        git(repo, 'config', '--local', '--unset-all', 'telonion.approvedFile', '^' + identity + '$')
    else:
        git(repo, 'config', '--local', '--replace-all', 'telonion.approvedFile', identity, '^' + identity + '$')


def destination_states(repo, git_env=None):
    states = {}
    for name, (mode, key) in destinations(repo, git_env).items():
        if mode != 'removed':
            try:
                if named_endpoint(repo, name, git_env) != key:
                    mode = 'endpoint changed'
            except GitError:
                mode = 'endpoint unavailable'
        states[name] = mode
    return states


def destination_labels(states, clean):
    return clean(', '.join(f'{clean(name)} ({mode})' for name, mode in states.items()))


def describe_destinations(repo):
    return destination_labels(destination_states(repo), cleaner(read_words(repo)))


def approved_files(repo, git_env=None):
    values = set(config(repo, 'telonion.approvedFile', '--local', git_env=git_env))
    if not all(_HASH.fullmatch(value) for value in values):
        raise GitError('the release file approvals could not be read')
    return values


# Direct-publish approvals live in separate local settings. The Git hook never consults them.
PUBLISH_DESTINATION = 'telonion.publishDestination'
PUBLISH_FILE = 'telonion.publishFile'


def publish_repository(repo):
    """Use the repository selected by -C, even if a caller inherited another worktree's Git environment."""
    if not repo:
        raise GitError('select the repository with -C')
    env = os.environ.copy()
    for key in ('GIT_DIR', 'GIT_COMMON_DIR', 'GIT_WORK_TREE'):
        env.pop(key, None)
    common = git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir', env=env, binary=True)
    return os.fsdecode(common.removesuffix(b'\n')), env


def publish_key(target):
    """Identity from actual upload settings. The branch may itself contain slashes."""
    fields = (target or '').split('/', 4)
    if len(fields) == 5:
        service, account, project, environment, branch = fields
        if (service == 'cloudflare-pages' and re.fullmatch('[0-9a-fA-F]{32}', account)
                and re.fullmatch('[a-z0-9](?:[a-z0-9-]*[a-z0-9])?', project)
                and environment in ('production', 'preview') and branch.isprintable()
                and not any(c.isspace() for c in branch) and all(p not in ('', '.', '..') for p in branch.split('/'))):
            parts = ('publish-destination-v1', service, account.lower(), project, environment, branch)
            return fingerprint(*(part.encode('utf-8') for part in parts))
    raise GitError('use cloudflare-pages/ACCOUNT/PROJECT/production/BRANCH or its preview equivalent')


def publish_approvals(repo, setting_name, env):
    return publish_hashes(config(repo, setting_name, '--local', git_env=env))


def publish_hashes(entries):
    values = set(entries)
    if not all(_HASH.fullmatch(v) for v in values):
        raise GitError('the publish approvals could not be read')
    return values


def set_publish_approval(repo, setting_name, identity, remove, env):
    current = publish_approvals(repo, setting_name, env)
    if remove:
        if identity not in current:
            return False
        git(repo, 'config', '--local', '--fixed-value', '--unset-all', setting_name, identity, env=env)
    else:
        git(repo, 'config', '--local', '--fixed-value', '--replace-all', setting_name, identity, identity, env=env)
    return True


def set_publish_destination(repo, target, remove=False):
    key = publish_key(target)
    _, env = publish_repository(repo)
    set_publish_approval(repo, PUBLISH_DESTINATION, key, remove, env)
