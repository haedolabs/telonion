"""A receipt records a local inspection decision, never its excerpts, paths, or endpoint."""
import json
import os
import uuid
from contextlib import ExitStack
from datetime import datetime, timezone

from .scan import git


def inspection_record(source, remote, code, reasons, reading, policy, word_list_loaded):
    counts = reading or {}
    decision = 'passed' if code == 0 else 'held'
    if 'error' in reasons:
        decision = 'incomplete'
    opaque = counts.get('opaque', ())
    return dict(version=1, time=datetime.now(timezone.utc).isoformat(), source=source, destination=remote,
                decision=decision, reasons=sorted(reasons), policy=policy, word_list_loaded=word_list_loaded,
                approved_files=counts.get('approved_files', 0), ref_updates=counts.get('ref_updates', 0),
                inspected=reading is not None, commits=counts.get('commits', 0),
                added_lines=counts.get('lines', 0), new_names=counts.get('files', 0),
                name_only=len(opaque), lfs=sum(kind == 'LFS' for _, _, _, kind in opaque),
                receiver_listing=counts.get('receiver_listing', 'not_used'),
                finding_counts=counts.get('finding_counts') or
                               {'private_word': len(counts.get('private', ())),
                                'credential': len(counts.get('credentials', ())),
                                'code_file': len(counts.get('code', ())),
                                'credit_line': len(counts.get('credits', ()))},
                finding_truncated=counts.get('finding_truncated', []))


def receipt_folder(common):
    return os.path.join(common, 'info', 'telonion-receipts')


def _directory_descriptors():
    return (hasattr(os, 'O_DIRECTORY') and hasattr(os, 'O_NOFOLLOW') and os.stat in os.supports_follow_symlinks
            and {os.open, os.mkdir, os.rename, os.stat, os.unlink} <= os.supports_dir_fd)


def _open_store(common, stage_dirs, stack):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent, chain = None, []
    for name in (common, 'info', 'telonion-receipts'):
        try:
            fd = os.open(name, flags, dir_fd=parent)
        except FileNotFoundError:
            if parent is None:
                raise
            try:
                os.mkdir(name, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
            fd = os.open(name, flags, dir_fd=parent)
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) in stage_dirs:
            raise OSError('receipt directory overlaps the stage')
        chain.append((parent, name, info))
        parent = fd
    return parent, chain


def _verify_store(chain):
    for parent, name, opened in chain:
        current = os.lstat(name) if parent is None else os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not os.path.samestat(opened, current):
            raise OSError('receipt directory changed')


def _git_store_by_path(common):
    folder, chain = os.path.realpath(common), []
    for name in ('info', 'telonion-receipts'):
        folder = os.path.join(folder, name)
        if os.path.normcase(os.path.realpath(folder)) != os.path.normcase(folder):
            raise OSError('receipt directory is linked')
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            if not os.path.isdir(folder) or os.path.islink(folder):
                raise OSError('receipt directory unavailable') from None
        chain.append((None, folder, os.lstat(folder)))
    return folder, chain


def save_receipt(repo, record, *, common=None, stage_dirs=None):
    if common is None:
        common = git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir').removesuffix('\n')
    with ExitStack() as stack:
        folder, store = '', None
        if _directory_descriptors():
            store, chain = _open_store(common, stage_dirs or (), stack)
        elif stage_dirs is None:
            folder, chain = _git_store_by_path(common)
        else:
            raise OSError('receipt directory cannot be verified')
        identifier = uuid.uuid4().hex
        pending = os.path.join(folder, '.pending-' + identifier)
        final = os.path.join(folder, identifier + '.json')
        fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=store)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(record, f, indent=2)
                f.write('\n')
            _verify_store(chain)
            os.replace(pending, final, src_dir_fd=store, dst_dir_fd=store)
            try:
                _verify_store(chain)
            except OSError:
                os.unlink(final, dir_fd=store)
                raise
        finally:
            try:
                os.unlink(pending, dir_fd=store)
            except FileNotFoundError:
                pass
