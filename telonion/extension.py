"""Register the GUI with the local hub's version 1 extension protocol."""
from contextlib import suppress
import http.client
import json
import os
from pathlib import Path
import plistlib
import select
import shutil
import subprocess
import sys
import tempfile

from . import VERSION, fingerprint
from .destinations import publish_repository
from .hook import LAUNCHER, PY
from .policy import PolicyRepository
from .scan import GitError, repository_root

STOP_HEADER = 'X-Telonion-Control'
WINDOW_HEADER = 'X-Telonion-Window'
LOGIN_ITEM = 'com.haedolabs.telonion'
HUB_STATE = Path('~/Library/Application Support/LocalModels')


def origin(port):
    return 'http://127.0.0.1' if port == 80 else f'http://127.0.0.1:{port}'


def window_path(repo):
    """A GUI for another worktree on the same port cannot answer the registered menu or page."""
    return '/repository/' + fingerprint(repo)


def window_identity(repository):
    """This version and this exact checkout. The address depends on the path alone, which a later checkout can reuse."""
    return fingerprint(VERSION, repr(repository))


def _directory_identity(repo):
    info = os.stat(repo)
    birth = getattr(info, 'st_birthtime', info.st_ctime if os.name == 'nt' else None)
    identity = dict(inode=info.st_ino, birth=birth)
    if not birth:
        identity['device'] = info.st_dev
    return identity


def _same_directory(registered, current):
    """A volume's device number can change when the computer restarts, so it counts only where the file system gives no
    creation time to tell a directory from one that reused its inode."""
    return isinstance(registered, dict) and current.items() <= registered.items()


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
                raise GitError('stop the registered window and remove its entry before registering a different one'
                               ) from None
    finally:
        os.unlink(temp)


def _login_path(state):
    """The launch agent that starts the registered window at login. It belongs to the hub's own state folder, so a
    registration in another one never changes it; None there and off macOS."""
    if sys.platform != 'darwin' or os.path.realpath(state) != os.path.realpath(HUB_STATE.expanduser()):
        return None
    return Path('~/Library/LaunchAgents').expanduser() / (LOGIN_ITEM + '.plist')


def _login_item(repo, port):
    # launchd's own PATH may not hold the Git that reads this repository.
    git = shutil.which('git')
    folders = ([os.path.dirname(os.path.abspath(git))] if git else []) + ['/usr/bin', '/bin', '/usr/sbin', '/sbin']
    item = dict(Label=LOGIN_ITEM, RunAtLoad=True, ProcessType='Interactive',
                ProgramArguments=[PY, LAUNCHER, 'extension', '-C', repo, '--port', str(port), 'run'],
                EnvironmentVariables=dict(PATH=os.pathsep.join(dict.fromkeys(folders))))
    try:
        return plistlib.dumps(item)
    except ValueError:
        raise GitError('a login item cannot name this repository path') from None


def _check_login(path):
    """Refuse a login item that Telonion did not write."""
    if not os.path.lexists(path):
        return
    if path.is_symlink() or not path.is_file():
        raise GitError('the login item is not a regular file')
    try:
        item = plistlib.loads(path.read_bytes())
    except Exception:  # a malformed property list raises errors of many types
        raise GitError('the existing login item could not be read') from None
    command = item.get('ProgramArguments') if isinstance(item, dict) else None
    if not (isinstance(command, list) and len(command) == 8 and item.get('Label') == LOGIN_ITEM
            and os.path.basename(str(command[1])) == os.path.basename(LAUNCHER)
            and command[2:4] == ['extension', '-C'] and command[5] == '--port' and command[7] == 'run'):
        raise GitError('another program owns the login item')


def _write_login(path, data):
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.telonion-')
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(data)
            os.replace(temp, path)
        except BaseException:
            os.unlink(temp)
            raise
    except OSError:
        raise GitError('the extension is registered, but its login item could not be written') from None


def _validate_registration(manifest, repo, port):
    """Bind recovery to the registered loopback page and the original directory identity."""
    url = origin(port) + window_path(repo)
    run = manifest.get('run')
    command = run.get('command') if isinstance(run, dict) else None
    if (manifest.get('open') != url or manifest.get('menu') != url + '/menu'
            or not isinstance(command, list) or run.get('verbs') != ['start']
            or len(command) < 7 or command[-5:] != ['extension', '-C', repo, '--port', str(port)]):
        raise GitError('the registered GUI manifest is for another path or port, or is not valid')
    identity = manifest.get('repository')
    if not os.path.lexists(repo):
        if not isinstance(identity, dict):
            raise GitError('moved-checkout recovery needs a current registered manifest')
        return
    if not os.path.isdir(repo):
        raise GitError('the registered checkout is unavailable')
    _, env = publish_repository(repo)
    if repository_root(repo, env) != repo or (
            identity is not None and not _same_directory(identity, _directory_identity(repo))):
        raise GitError('the registered checkout has been replaced')


def _running(repo, port):
    """Whether the window on the port is the one a start would open."""
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        conn.request('GET', window_path(repo) + '/menu')
        served = conn.getresponse().getheader(WINDOW_HEADER)
        return served == window_identity(PolicyRepository.locate(repo)[0])
    except (http.client.HTTPException, OSError):
        return False
    finally:
        conn.close()


def _start(repo, port):
    """Start the window in the background. Return False if it was already running, from a login or an earlier start."""
    child = subprocess.Popen([sys.executable, LAUNCHER, 'gui', '-C', repo, '--port', str(port), '--no-open'],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    with child.stdout as pipe:
        expected = f'Telonion GUI: {origin(port)}/\n'.encode()
        if select.select([pipe], [], [], 10)[0] and pipe.readline(256) == expected:
            return True
    if child.poll() is None:
        child.terminate()
    child.wait()
    if _running(repo, port):
        return False
    raise GitError('the GUI could not start; stop any earlier GUI still open, or check the registered path and port')


def _run(path, repo, port):
    """Serve the registered window in the foreground, for the login item, which can outlive its registration."""
    from .gui import serve
    manifest = _existing(path)
    if manifest is None:
        raise GitError('the extension is not registered')
    _validate_registration(manifest, repo, port)
    return serve(repo, port, False)


def _stop_paths(repo):
    """The paths a stop can mean by REPO: the path as given and then with its links followed, all that is left of a
    checkout that moved, and the root of the repository there, which a start would open."""
    paths = [repo]
    with suppress(GitError, OSError):  # a deleted current folder has no path of its own
        paths.append(os.path.realpath(repo))
        _, env = publish_repository(repo)
        paths.append(repository_root(repo, env))
    return list(dict.fromkeys(paths))


def _stop(repo, port):
    """Stop the window for this path. Return False if the port answers for another one."""
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        conn.request('POST', window_path(repo) + '/stop', headers={STOP_HEADER: 'stop'})
        return conn.getresponse().status == 204
    except ConnectionRefusedError:
        return True  # already stopped
    except (http.client.HTTPException, OSError):
        raise GitError('the GUI could not be reached') from None
    finally:
        conn.close()


def extension(action, repo, port):
    state = Path(os.environ.get('LOCALMODELS_STATE') or HUB_STATE).expanduser()
    path = state / 'extensions/telonion.json'
    login = _login_path(state)
    if action == 'remove':
        if login:
            _check_login(login)
        if _existing(path) is not None:
            path.unlink(missing_ok=True)
        if login:
            login.unlink(missing_ok=True)
        print('Telonion extension unregistered.')
        return 0
    if not 1 <= port <= 65535:
        raise GitError('the extension needs a fixed port from 1 to 65535')
    if action == 'stop':
        manifest = _existing(path)
        paths = _stop_paths(repo)
        if manifest is not None:
            repo = next((p for p in paths if manifest.get('open') == origin(port) + window_path(p)), paths[-1])
            _validate_registration(manifest, repo, port)
            paths = [repo]
        elif not os.path.isdir(repo):
            raise GitError('the registered GUI manifest is unavailable')
        if not any(_stop(p, port) for p in paths):
            raise GitError('the GUI for this repository did not accept the stop request')
        print('Telonion GUI stopped.')
        return 0
    _, env = publish_repository(repo)
    root = repository_root(repo, env)
    if action == 'install':
        if login:
            _check_login(login)
            item = _login_item(root, port)
        _install(path, _manifest(root, port))
        if login:
            _write_login(login, item)
        print('Telonion extension registered.' + (' It starts at each login.' if login else ''))
    elif action == 'run':
        return _run(path, root, port)
    else:
        manifest = _existing(path)
        if manifest is not None:
            _validate_registration(manifest, root, port)
        print('Telonion GUI started.' if _start(root, port) else 'Telonion GUI is already running.')
    return 0
