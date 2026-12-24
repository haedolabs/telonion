"""Send configured word patterns to a private native pipe only after the macOS viewer authenticates."""
import json
import os
from pathlib import Path
import plistlib
import select
import subprocess
import tempfile
import threading

from .policy import read_policy
from .scan import GitError, cleaner


NATIVE = Path(__file__).resolve().parent / 'native'


def term_payload(repo):
    """Keep the configured spelling, including a literal that was not a valid regular expression."""
    terms = {'blocked': [], 'permitted': []}
    clean = cleaner(None)  # Reveal words, still mask credentials and endpoint addresses.

    def collect(group, value):
        terms[group].append(clean(value))

    read_policy(repo, on_pattern=collect)
    return json.dumps(terms, ensure_ascii=True).encode('ascii')


def deliver(child, repo):
    """The only successful native response is one fixed byte. No term is returned over HTTP or stdout."""
    try:
        with child.stdin, child.stdout:
            if not select.select([child.stdout], [], [], 120)[0] or child.stdout.read(1) != b'\x01':
                return
            try:
                payload = term_payload(repo)
            except Exception:
                # No partial lists or parser diagnostics cross the boundary. EOF means the policy was unavailable.
                payload = b''
            child.communicate(input=payload, timeout=75)
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        if child.poll() is None:
            child.kill()
        child.wait()


def _environment():
    # The viewer needs neither Git settings nor the server’s environment, credentials, or toolchain overrides.
    return {'HOME': os.path.expanduser('~'), 'TMPDIR': tempfile.gettempdir(), 'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'}


def write_info(path):
    with path.open('wb') as info:
        plistlib.dump(dict(CFBundleExecutable='Telonion', CFBundleIdentifier='com.haedolabs.telonion.terms',
                           CFBundleName='Telonion', CFBundleDisplayName='Telonion™', CFBundlePackageType='APPL',
                           LSUIElement=True, NSHighResolutionCapable=True), info)


def build_viewer(folder):
    """Build only the shipped source, in the server's private directory. No list data participates in the build."""
    contents = Path(folder, 'Telonion.app', 'Contents')
    binary = contents / 'MacOS' / 'Telonion'
    binary.parent.mkdir(parents=True)
    write_info(contents / 'Info.plist')
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                 env=_environment(), cwd=folder, check=True)
    subprocess.run(['/usr/bin/xcode-select', '-p'], timeout=5, **quiet)
    subprocess.run(['/usr/bin/xcrun', 'swiftc', str(NATIVE / 'Terms.swift'), str(NATIVE / 'main.swift'),
                    '-o', str(binary)], timeout=90, **quiet)
    return binary


class NativeViewer:
    def __init__(self, repo):
        self.repo = repo
        self.lock = threading.Lock()
        self.folder = None
        self.binary = None
        self.child = None

    def open(self):
        with self.lock:
            if self.child is not None and self.child.poll() is None:
                return
            # macOS clears files left unused in the temporary folder for a few days, Info.plist sooner than the program.
            if self.folder is None or not self.binary.is_file():
                folder = tempfile.TemporaryDirectory(prefix='telonion-view-')
                try:
                    binary = build_viewer(folder.name)
                except (OSError, subprocess.SubprocessError) as error:
                    folder.cleanup()
                    raise GitError("The native viewer could not be built. It needs Apple’s Command Line Tools.") from error
                earlier, self.folder, self.binary = self.folder, folder, binary
                if earlier is not None:
                    earlier.cleanup()
            elif not (info := self.binary.parents[1] / 'Info.plist').is_file():
                write_info(info)
            self.child = subprocess.Popen([str(self.binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, cwd=self.folder.name, env=_environment(),
                                          start_new_session=True)
            threading.Thread(target=self._session, args=(self.child,), daemon=True).start()

    def _session(self, child):
        try:
            deliver(child, self.repo)
        finally:
            with self.lock:
                if self.child is child:
                    self.child = None

    def close(self):
        with self.lock:
            if self.child is not None and self.child.poll() is None:
                self.child.kill()
                self.child.wait()
            if self.folder is not None:
                self.folder.cleanup()
                self.folder = None
