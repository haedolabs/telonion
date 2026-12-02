"""The verifier embedded in a pinned wrapper runs before any installed application code."""
import hashlib
import os
from pathlib import Path
import sys


def tree_digest(root):
    files, pending = {}, [root]
    while pending:
        path = pending.pop()
        if path.is_symlink():
            raise ValueError('unexpected link')
        if path.is_dir():
            pending.extend(path.iterdir())
        elif path.is_file():
            files[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).digest()
        else:
            raise ValueError('unexpected entry')
    digest = hashlib.sha256(b'telonion-runtime-v1\0')
    for name, contents in sorted(files.items()):
        digest.update(name.encode('utf-8') + b'\0' + contents)
    return digest.hexdigest()


def matches(root):
    try:
        return tree_digest(root) == root.name
    except (ValueError, OSError):
        return False


if __name__ == '__main__':
    if not matches(Path(sys.argv[1]).parents[1]):
        sys.exit('Telonion: the pinned hook installation could not be verified')
    os.execv(sys.executable, [sys.executable, '-I', '-B', *sys.argv[1:]])
