"""Register the GUI with the local hub's version 1 extension protocol."""
import http.client
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile

from . import VERSION, fingerprint
from .destinations import publish_repository
from .hook import LAUNCHER
from .scan import GitError, repository_root

STOP_HEADER = 'X-Telonion-Control'


def origin(port):
    return 'http://127.0.0.1' if port == 80 else f'http://127.0.0.1:{port}'


def window_path(repo):
    """A GUI for another worktree on the same port cannot answer the registered menu or page."""
    return '/repository/' + fingerprint(repo)


def _directory_identity(repo):
    info = os.stat(repo)
    birth = getattr(info, 'st_birthtime', info.st_ctime if os.name == 'nt' else None)
    return dict(device=info.st_dev, inode=info.st_ino, birth=birth)


def _manifest(repo, port):
    url = origin(port) + window_path(repo)
    return dict(extension=1, id='telonion', name='Telonion™', version=VERSION, maker='Haedo Labs™',
                menu=url + '/menu', open=url, repository=_directory_identity(repo),
                run=dict(command=[sys.executable, LAUNCHER, 'extension', '-C', repo, '--port', str(port)],
                         verbs=['start']))


def _existing(path):
    if path.is_symlink():
        raise GitError('the extension entry is a symbolic link')
    try:
        manifest = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except (ValueError, OSError):
        raise GitError('the existing extension entry could not be read') from None
    if not (isinstance(manifest, dict) and manifest.get('extension') == 1 and manifest.get('id') == 'telonion'
            and manifest.get('name') == 'Telonion™' and manifest.get('maker') == 'Haedo Labs™'):
        raise GitError('another extension owns this entry')
    return manifest


def _install(path, manifest):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Publish a complete private file without replacing a concurrent registration.
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.telonion-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(manifest, f, indent=2)
            f.write('\n')
        try:
            os.link(temp, path)
        except FileExistsError:
            if _existing(path) != manifest:
                raise GitError('remove the existing extension entry before registering a different one') from None
    finally:
        os.unlink(temp)


def _validate_registration(manifest, repo, port):
    """Bind recovery to the registered loopback page and the original directory identity."""
    url = origin(port) + window_path(repo)
    run = manifest.get('run', {})
    command = run.get('command', [])
    if (manifest.get('open') != url or manifest.get('menu') != url + '/menu' or run.get('verbs') != ['start']
            or len(command) < 7 or command[-5:] != ['extension', '-C', repo, '--port', str(port)]):
        raise GitError('the registered GUI manifest is not valid for this repository')
    identity = manifest.get('repository')
    if not os.path.lexists(repo):
        if not isinstance(identity, dict):
            raise GitError('moved-checkout recovery needs a current registered manifest')
        return
    if not os.path.isdir(repo):
        raise GitError('the registered checkout is unavailable')
    _, env = publish_repository(repo)
    if repository_root(repo, env) != repo or identity is not None and _directory_identity(repo) != identity:
        raise GitError('the registered checkout has been replaced')


def _start(repo, port):
    child = subprocess.Popen([sys.executable, LAUNCHER, 'gui', '-C', repo, '--port', str(port), '--no-open'],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    with child.stdout as pipe:
        expected = f'Telonion GUI: {origin(port)}/\n'.encode()
        if select.select([pipe], [], [], 10)[0] and pipe.readline(256) == expected:
            return
    if child.poll() is None:
        child.terminate()
    child.wait()
    raise GitError('the GUI could not start; check the registered repository and port')


def _stop(repo, port):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        conn.request('POST', window_path(repo) + '/stop', headers={STOP_HEADER: 'stop'})
        if conn.getresponse().status != 204:
            raise GitError('the GUI for this repository did not accept the stop request')
    except ConnectionRefusedError:
        pass  # already stopped
    except (http.client.HTTPException, OSError):
        raise GitError('the GUI could not be reached') from None
    finally:
        conn.close()


def extension(action, repo, port):
    state = Path(os.environ.get('LOCALMODELS_STATE') or '~/Library/Application Support/LocalModels').expanduser()
    path = state / 'extensions/telonion.json'
    if action == 'remove':
        if _existing(path) is not None:
            path.unlink(missing_ok=True)
        print('Telonion extension unregistered.')
        return 0
    if not 1 <= port <= 65535:
        raise GitError('the extension needs a fixed port from 1 to 65535')
    if action == 'stop':
        manifest = _existing(path)
        if manifest is not None:
            _validate_registration(manifest, repo, port)
        elif not os.path.isdir(repo):
            raise GitError('the registered GUI manifest is unavailable')
        _stop(repo, port)
        print('Telonion GUI stopped.')
        return 0
    _, env = publish_repository(repo)
    root = repository_root(repo, env)
    if action == 'install':
        _install(path, _manifest(root, port))
        print('Telonion extension registered.')
    else:
        _start(root, port)
        print('Telonion GUI started.')
    return 0
