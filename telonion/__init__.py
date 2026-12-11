"""Telonion: reads what a git push would make public, and stops a push that holds a private word or a credential."""
import hashlib
import os

NAME = 'Telonion'
VERSION = '0.5.1'
GUI_PORT = 31337


def fingerprint(*parts):
    """A local approval identity, with an unambiguous boundary between fields."""
    return hashlib.sha256(b'\0'.join(os.fsencode(p) for p in parts)).hexdigest()


def count(n, one, many=None):
    """'1 commit', '2 commits'."""
    return f'{n} {one if n == 1 else (many or one + "s")}'


def listed(items, word='and'):
    """'a', 'a and b', 'a, b, and c' (or with `word` 'or')."""
    items = list(items)
    if len(items) < 3:
        return f' {word} '.join(items)
    return f'{", ".join(items[:-1])}, {word} {items[-1]}'


def short_path(path, clean=None):
    """Display a path under the home folder from ~, masking both spellings when a policy is supplied."""
    if clean is not None:
        path = clean(os.fspath(path))
    home = os.path.expanduser('~')
    if path == home or path.startswith(home + os.sep):
        short = '~' + path[len(home):]
        return clean(short) if clean is not None else short
    return path
