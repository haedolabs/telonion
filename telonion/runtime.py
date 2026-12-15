"""Install and verify a content-addressed copy of the hook command."""
import os
from pathlib import Path
import re
import tempfile

from .scan import GitError, config
from .verify import matches, tree_digest


_ROOT = Path(__file__).resolve().parents[1]
_FILES = ('bin/telonion', 'bin/pushgate', 'LICENSE', 'brand/logo-32.png', 'docs/name-dark.svg',
          'telonion/native/Terms.swift', 'telonion/native/main.swift', 'telonion/ui/OFL.txt',
          'telonion/ui/style.css', 'telonion/ui/page.html', 'telonion/ui/libre-franklin-400.woff2',
          'telonion/ui/libre-franklin-500.woff2')
_MODULES = ('__init__', 'cli', 'content', 'credits', 'destinations', 'directory', 'extension', 'gui', 'hook',
            'policy', 'preview', 'receipts', 'results', 'reveal', 'runtime', 'scan', 'verify')


def _folder():
    return Path.home() / '.local/share/telonion/releases'


def launcher(release):
    return str(_folder() / release / 'bin/telonion')


def command(python, release):
    verifier = (_folder() / release / 'telonion/verify.py').read_text(encoding='utf-8')
    return [python, '-I', '-B', '-c', verifier, launcher(release)]


def configured(repo):
    values = config(repo, 'telonion.hookRelease', '--local')
    if not values:
        return None
    if len(values) != 1 or not re.fullmatch(r'[a-f0-9]{64}', values[0]):
        raise GitError('the pinned hook release setting could not be read')
    return values[0]


def verified(release):
    return matches(_folder() / release)


def _populate(stage):
    for name in (*_FILES, *(f'telonion/{module}.py' for module in _MODULES)):
        path = stage / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes((_ROOT / name).read_bytes())
        path.chmod(0o500 if name.startswith('bin/') else 0o400)
    return tree_digest(stage)


def pin():
    parent = _folder()
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as temp:
        stage = Path(temp) / 'runtime'
        release = _populate(stage)
        target = parent / release
        if not target.exists():
            try:
                os.rename(stage, target)
            except OSError:
                if not target.is_dir():
                    raise
    if not verified(release):
        raise GitError('the pinned hook installation does not match its digest')
    return release


def repair(release):
    """Rebuild exactly the selected runtime from a source with the same digest, preserving the damaged copy."""
    if verified(release):
        return release
    parent = _folder()
    target = parent / release
    try:
        with tempfile.TemporaryDirectory(dir=parent) as temp:
            stage = Path(temp) / 'runtime'
            if _populate(stage) != release:
                raise GitError('the current source does not match the selected pinned release')
            backup = None
            if os.path.lexists(target):
                backup = Path(tempfile.mkdtemp(prefix=release + '.damaged-', dir=parent))
                backup.rmdir()
                os.rename(target, backup)
            try:
                os.rename(stage, target)
            except OSError:
                if backup is not None and not os.path.lexists(target):
                    os.rename(backup, target)
                raise
    except GitError:
        raise
    except OSError:
        raise GitError('the selected pinned release could not be repaired') from None
    if not verified(release):
        raise GitError('the repaired pinned hook installation does not match its digest')
    return release
