"""Explicit pinned-runtime and registered-GUI recovery."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

from _helpers import BIN, Box
from telonion import hook


class Recovery(Box):
    def setUp(self):
        super().setUp()
        self.words('sandpiper\n')
        self.repo_dir = self.repo()
        self.commit(self.repo_dir, {'notes': 'ready\n'})
        self.git(self.repo_dir, 'remote', 'add', 'origin', self.bare())

    def command(self, *args):
        return subprocess.run([sys.executable, BIN, *args], cwd=self.box, capture_output=True, text=True, timeout=30)

    def test_pinned_runtime_repairs_only_the_selected_digest_and_preserves_damage(self):
        self.assertTrue(hook.install(self.repo_dir, pin=True)[0])
        release = hook.runtime.configured(self.repo_dir)
        module = Path(hook.runtime.launcher(release)).parents[1] / 'telonion/scan.py'
        module.chmod(0o600)
        module.write_text('damage\n')
        done, message = hook.install(self.repo_dir, repair=True)
        self.assertTrue(done, message)
        self.assertEqual(hook.runtime.configured(self.repo_dir), release)
        self.assertTrue(hook.runtime.verified(release))
        damaged = list(module.parents[2].glob(release + '.damaged-*'))
        self.assertEqual(len(damaged), 1)
        self.assertEqual((damaged[0] / 'telonion/scan.py').read_text(), 'damage\n')
        result = self.command('check', '--live', '-C', self.repo_dir, 'main')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_repair_never_silently_selects_a_different_source_version(self):
        self.assertTrue(hook.install(self.repo_dir, pin=True)[0])
        release = hook.runtime.configured(self.repo_dir)
        module = Path(hook.runtime.launcher(release)).parents[1] / 'telonion/scan.py'
        module.chmod(0o600)
        module.write_text('damage\n')
        from unittest.mock import patch
        with patch.object(hook.runtime, '_ROOT', Path(self.box, 'other-source')):
            with self.assertRaises(hook.GitError):
                hook.install(self.repo_dir, repair=True)
        self.assertEqual(hook.runtime.configured(self.repo_dir), release)
        self.assertFalse(hook.runtime.verified(release))

    def test_registered_gui_can_be_stopped_after_its_checkout_moves(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        state = Path(self.box, 'hub')
        os.environ['LOCALMODELS_STATE'] = str(state)
        args = ('-C', self.repo_dir, '--port', str(port))
        self.assertEqual(self.command('extension', 'install', *args).returncode, 0)
        started = self.command('extension', 'start', *args)
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
        moved = Path(self.box, 'moved-repository')
        os.rename(self.repo_dir, moved)
        stopped = self.command('extension', 'stop', *args)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        manifest = json.loads((state / 'extensions/telonion.json').read_text())
        self.assertIn('repository', manifest)

    def test_legacy_manifest_stops_in_place_but_does_not_recover_a_missing_checkout(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        state = Path(self.box, 'hub')
        os.environ['LOCALMODELS_STATE'] = str(state)
        args = ('-C', self.repo_dir, '--port', str(port))
        self.assertEqual(self.command('extension', 'install', *args).returncode, 0)
        path = state / 'extensions/telonion.json'
        manifest = json.loads(path.read_text())
        del manifest['repository']
        path.write_text(json.dumps(manifest))
        self.assertEqual(self.command('extension', 'stop', *args).returncode, 0)
        os.rename(self.repo_dir, Path(self.box, 'moved'))
        self.assertNotEqual(self.command('extension', 'stop', *args).returncode, 0)

    def test_recovery_rejects_a_replacement_checkout_or_invalid_manifest(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        state = Path(self.box, 'hub')
        os.environ['LOCALMODELS_STATE'] = str(state)
        args = ('-C', self.repo_dir, '--port', str(port))
        self.assertEqual(self.command('extension', 'install', *args).returncode, 0)
        replacement = Path(self.box, 'replacement')
        os.rename(self.repo_dir, replacement)
        self.repo('repo')
        result = self.command('extension', 'stop', *args)
        self.assertNotEqual(result.returncode, 0)
        os.rename(self.repo_dir, Path(self.box, 'new-checkout'))
        os.rename(replacement, self.repo_dir)
        (state / 'extensions/telonion.json').write_text('{"extension":1,"id":"telonion"}')
        self.assertNotEqual(self.command('extension', 'stop', *args).returncode, 0)
