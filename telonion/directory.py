"""Inspect the bytes of a prepared directory for a direct publisher. No index, remote, or uploader is involved."""
import errno
import hashlib
import os
import re
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import fingerprint
from .content import scan_stream
from .destinations import (PUBLISH_DESTINATION, PUBLISH_FILE, publish_approvals, publish_hashes, publish_key,
                           publish_repository, set_publish_approval)
from .receipts import receipt_folder, save_receipt
from .scan import (OPAQUE_NAME, GitError, cleaner, config_records, credential_spans, env, git, key_file,
                   read_words, unapproved_code)


class DirectoryError(OSError):
    """A fixed reason code, safe to return even when the word lists are unavailable."""


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _check_stamp(expected, actual):
    if _stamp(actual) != _stamp(expected):
        raise DirectoryError('directory_changed')


@contextmanager
def _opened(parent, name, info, *, directory):
    """Open the entry we enumerated. Never follow a replacement link or wait on a replacement FIFO."""
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected_type(info.st_mode):
        raise DirectoryError('unsupported_entry')
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if directory:
        flags |= os.O_DIRECTORY
    try:
        fd = os.open(name, flags, dir_fd=parent)
    except OSError as e:
        if e.errno in (errno.ENOENT, errno.ELOOP, errno.ENOTDIR):
            raise DirectoryError('directory_changed') from None
        raise
    try:
        _check_stamp(info, os.fstat(fd))
        yield fd
        _check_stamp(info, os.fstat(fd))
        _check_stamp(info, os.stat(name, dir_fd=parent, follow_symlinks=False))
    finally:
        os.close(fd)


def _root(directory):
    if (not all(hasattr(os, flag) for flag in ('O_NOFOLLOW', 'O_DIRECTORY', 'O_NONBLOCK'))
            or os.open not in os.supports_dir_fd or os.listdir not in os.supports_fd
            or os.stat not in os.supports_dir_fd or os.stat not in os.supports_follow_symlinks):
        raise DirectoryError('unsupported_filesystem')
    if not directory:
        raise DirectoryError('directory_unreadable')
    # A trailing slash or /. would make stat follow a link at the root. Preserve the meaning of interior '..'.
    path = os.fsdecode(directory).rstrip('/') or '/'
    while path.endswith('/.'):
        path = path[:-2].rstrip('/') or '/'
    return _opened(None, path, os.stat(path, follow_symlinks=False), directory=True)


def _entries(parent, prefix=''):
    for name in sorted(os.listdir(parent)):
        path = prefix + name
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            with _opened(parent, name, info, directory=True) as child:
                yield parent, name, path, info
                yield from _entries(child, path + '/')
        elif stat.S_ISREG(info.st_mode):
            yield parent, name, path, info
        else:
            raise DirectoryError('unsupported_entry')


def _text_reasons(text, words, exact=True):
    if words and (not exact or text not in words.publish_exact) and words.spans(text):
        yield 'private_word'
    if credential_spans(text)[0]:
        yield 'credential'


def read_file(parent, name, info, *, inspect=False, words=None):
    """Scan each contiguous text span. Only an intact line can use a publish-exact entry."""
    digest, first = hashlib.sha256(), {}
    binary = bool(OPAQUE_NAME.search(os.fsdecode(name)))
    def check_span(text, line_number, exact):
        for reason in _text_reasons(text, words, exact):
            first.setdefault(reason, line_number)

    with _opened(parent, name, info, directory=False) as fd, open(fd, 'rb', closefd=False) as stream:
        binary, size = scan_stream(stream, check_span if inspect else None, binary=binary, digest=digest)
        if size != info.st_size:
            raise DirectoryError('directory_changed')
    return digest.digest(), binary, first


def _file_key(destination, path, digest):
    return fingerprint('publish-file-v1', destination, path, digest.hex())


def _exact_entry(parent, name):
    # Some filesystems accept other spellings. Only a path listed in the stage can receive approval.
    if name not in os.listdir(parent):
        raise GitError('use the exact path in the prepared directory')
    return os.stat(name, dir_fd=parent, follow_symlinks=False)


def approve_directory_file(repo, directory, target, path, remove=False):
    key = publish_key(target)
    _, env = publish_repository(repo)
    if not remove and key not in publish_approvals(repo, PUBLISH_DESTINATION, env):
        raise GitError('approve this publish destination first')
    parts = path.split('/')
    if any(p in ('', '.', '..') for p in parts):
        raise GitError('use a file path relative to the prepared directory')
    with ExitStack() as stack:
        parent = stack.enter_context(_root(directory))
        for part in parts[:-1]:
            parent = stack.enter_context(_opened(parent, part, _exact_entry(parent, part), directory=True))
        name = parts[-1]
        digest, opaque, _ = read_file(parent, name, _exact_entry(parent, name))
    if not opaque:
        raise GitError('this file is read as text; it needs no binary approval')
    return set_publish_approval(repo, PUBLISH_FILE, _file_key(key, path, digest), remove, env)


def _tree_digest(entries):
    tree = hashlib.sha256(b'telonion-tree-v1\0')
    for path, (_, digest) in sorted(entries.items()):
        tree.update(b'D' if digest is None else b'F')
        tree.update(len(path).to_bytes(8, 'big'))
        tree.update(path)
        if digest is not None:
            tree.update(digest)
    return 'tree-v1:sha256:' + tree.hexdigest()


def _inspect_tree(directory, key, enrolled, approvals, words, allow_code, details, stage_dirs=None):
    entries, reasons, messages = {}, set(), []
    files = binary = approved = 0
    clean = cleaner(words)

    def hold(reason, path, line=None):
        reasons.add(reason)
        if details:
            where = clean(path) + (f':{line}' if line else '')
            messages.append(f'  {where}: {reason.replace("_", " ")}')

    if not enrolled:
        reasons.add('destination_unapproved')
    with _root(directory) as root:
        if stage_dirs is not None:
            root_info = os.fstat(root)
            stage_dirs.add((root_info.st_dev, root_info.st_ino))
        for parent, name, path, info in _entries(root):
            for reason in _text_reasons(path, words):
                hold(reason, path)
            digest = None
            if stat.S_ISREG(info.st_mode):
                files += 1
                if key_file(path):
                    hold('credential', path)
                if unapproved_code(path, allow_code):
                    hold('code_file', path)
                digest, opaque, found = read_file(parent, name, info, inspect=True, words=words)
                for reason, line in found.items():
                    hold(reason, path, line)
                if opaque:
                    binary += 1
                    if enrolled and _file_key(key, path, digest) in approvals:
                        approved += 1
                    else:
                        hold('binary_unapproved', path)
            elif stage_dirs is not None:
                stage_dirs.add((info.st_dev, info.st_ino))
            entries[os.fsencode(path)] = _stamp(info), digest

        # A file can change after we close it while we read a later file. Recheck membership and identities too.
        seen = 0
        for _, _, path, info in _entries(root):
            entry = entries.get(os.fsencode(path))
            if entry is None or entry[0] != _stamp(info):
                raise DirectoryError('directory_changed')
            seen += 1
        if seen != len(entries):
            raise DirectoryError('directory_changed')

    record = dict(version=1, source='directory', decision='held' if reasons else 'passed',
                  destination_id='sha256:' + key, tree_digest=_tree_digest(entries), files=files, binary=binary,
                  binary_approved=approved, reasons=sorted(reasons))
    return record, messages


def incomplete(reason, destination_id=None):
    return dict(version=1, source='directory', decision='incomplete', destination_id=destination_id,
                tree_digest=None, files=0, binary=0, binary_approved=0, reasons=[reason])


_POLICY_KEYS = r'^((telonion|pushgate)\.(words|allowcode)|telonion\.(requiredwordlist|publishdestination|publishfile))$'
_LOCAL_APPROVALS = (PUBLISH_DESTINATION.lower(), PUBLISH_FILE.lower())


def _publish_config(base, local_config, git_env, watch):
    records = config_records(base, '--show-scope', '--show-origin', '--get-regexp', _POLICY_KEYS, git_env=git_env)
    if len(records) % 3:
        raise DirectoryError('policy_unavailable')
    settings, local_origins, sources = {}, {}, set()
    for scope, origin, record in zip(records[::3], records[1::3], records[2::3]):
        name, separator, value = record.partition(b'\n')
        key = name.decode('ascii')
        path = None
        if origin.startswith(b'file:'):
            path = os.path.join(base, os.fsdecode(origin[5:]))
        # A normal config query follows includes; --local approvals belong only to the common config itself.
        if key in _LOCAL_APPROVALS:
            if scope != b'local' or path is None:
                continue
            if path not in local_origins:
                local_origins[path] = os.path.samefile(path, local_config)
            if not local_origins[path]:
                continue
        if path is not None:
            sources.add(path)
        settings.setdefault(key, []).append(value if separator else None)
    for path in sources:
        watch(path)
    return settings


def _word_paths(base, settings, git_env):
    values = settings.get('telonion.words') or settings.get('pushgate.words')
    if not values or env('WORDS', git_env):
        return []
    # Let Git apply its path interpolation to the captured values without consulting live settings again.
    lines = [b'[telonion]']
    for value in values:
        if value is None:
            raise DirectoryError('policy_unavailable')
        quoted = value.replace(b'\\', b'\\\\').replace(b'"', b'\\"').replace(b'\n', b'\\n')
        lines.append(b'words = "' + quoted + b'"')
    paths = git(base, 'config', '--file', '-', '-z', '--type=path', '--get-all', 'telonion.words',
                stdin=b'\n'.join(lines) + b'\n', env=git_env, binary=True)
    if not paths.endswith(b'\0'):
        raise DirectoryError('policy_unavailable')
    return paths[:-1].decode('utf-8').split('\0')


def _publish_policy(repo, common, git_env):
    files = {}

    def watch(path, opened=None):
        try:
            link = os.lstat(path)
        except FileNotFoundError:
            link_stamp = target = None
        else:
            link_stamp = target = _stamp(link)
            if stat.S_ISLNK(link.st_mode):
                try:
                    target = _stamp(os.stat(path))
                except FileNotFoundError:
                    target = None
        state = link_stamp, target
        if files.setdefault(path, state) != state or (opened is not None and _stamp(opened) != target):
            raise DirectoryError('policy_unavailable')
        return link_stamp is not None

    # Relative config origins are reported from Git's working directory, including for -C below the root.
    cdup = git(repo, 'rev-parse', '--show-cdup', env=git_env, binary=True).removesuffix(b'\n')
    base = os.path.realpath(os.path.join(repo, os.fsdecode(cdup)))
    local_config = os.path.join(common, 'config')
    watch(local_config)
    settings = _publish_config(base, local_config, git_env, watch)

    def values(key):
        return [(value or b'').decode('utf-8') for value in settings.get(key.lower(), ())]

    targets = publish_hashes(values(PUBLISH_DESTINATION))
    approvals = publish_hashes(values(PUBLISH_FILE))
    allow_code = values('telonion.allowCode') + values('pushgate.allowCode')
    words = read_words(base, common=common, git_env=git_env, configured=_word_paths(base, settings, git_env),
                       required=set(values('telonion.requiredWordList')), watch=watch)
    if settings != _publish_config(base, local_config, git_env, watch):
        raise DirectoryError('policy_unavailable')
    for path in files:
        watch(path)
    return targets, approvals, allow_code, words


def _receipt_inside_stage(directory, common):
    root = Path(os.path.realpath(directory))
    folder = Path(os.path.realpath(receipt_folder(common)))
    if root == folder or root in folder.parents or folder in root.parents:
        return True
    try:
        info = root.stat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    # On some filesystems two different path spellings identify the same directory.
    for parent in (folder, *folder.parents):
        try:
            if os.path.samestat(info, parent.stat()):
                return True
        except FileNotFoundError:
            continue
    return False


def _stage_directories(directory):
    """An incomplete inspection may not have visited every directory that would see a receipt write."""
    try:
        info = os.stat(directory, follow_symlinks=False)
    except (FileNotFoundError, NotADirectoryError):
        return set()
    if not stat.S_ISDIR(info.st_mode):
        return set()
    if not hasattr(os, 'fwalk'):
        raise DirectoryError('receipt_unavailable')

    def unreadable(error):
        raise error

    seen = set()
    for _, _, _, fd in os.fwalk(directory, follow_symlinks=False, onerror=unreadable):
        info = os.fstat(fd)
        seen.add((info.st_dev, info.st_ino))
    return seen


def inspect_directory(repo, directory, target, *, save=False, details=False, expected_destination=None,
                      expected_tree=None):
    """A path-free public result and optional masked findings for a person. Discard partial reads on error."""
    if (expected_destination is not None and not re.fullmatch(r'sha256:[0-9a-f]{64}', expected_destination)
            or expected_tree is not None and not re.fullmatch(r'tree-v1:sha256:[0-9a-f]{64}', expected_tree)):
        return incomplete('invalid_arguments'), []
    common = destination_id = None
    stage_dirs = set() if save else None
    failure = 'repository_unavailable'
    try:
        common, env = publish_repository(repo)
        failure = 'invalid_destination'
        key = publish_key(target)
        destination_id = 'sha256:' + key
        failure = 'policy_unavailable'
        targets, approvals, allow_code, words = _publish_policy(repo, common, env)
        failure = 'directory_unreadable'
        record, messages = _inspect_tree(directory, key, key in targets, approvals, words, allow_code, details, stage_dirs)
        mismatches = set(record['reasons'])
        if expected_destination is not None and record['destination_id'] != expected_destination:
            mismatches.add('destination_mismatch')
        if expected_tree is not None and record['tree_digest'] != expected_tree:
            mismatches.add('tree_mismatch')
        record['reasons'] = sorted(mismatches)
        if mismatches:
            record['decision'] = 'held'
    except (GitError, OSError, UnicodeError, RecursionError) as e:
        record = incomplete(str(e) if isinstance(e, DirectoryError) else failure, destination_id)
        messages = []
    if save and common is not None:
        try:
            # Writing the receipt inside the stage would change the very tree it identifies.
            if _receipt_inside_stage(directory, common):
                raise DirectoryError('receipt_unavailable')
            if record['decision'] == 'incomplete':
                stage_dirs = _stage_directories(directory)
            save_receipt(repo, record, common=common, stage_dirs=stage_dirs)
        except (OSError, UnicodeError, RecursionError):
            return incomplete('receipt_unavailable', destination_id), []
    return record, messages
