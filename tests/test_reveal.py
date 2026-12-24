"""The private viewer pipe, using only made-up lists. Tests never ask the user to authenticate."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from _helpers import TOKEN, Box
from telonion import reveal
from telonion.scan import GitError


class NativeTerms(Box):
    def setUp(self):
        super().setUp()
        self.repo_dir = self.repo()

    def test_only_configured_patterns_are_projected_after_a_complete_read(self):
        self.words('# private comment\nquokka[\ninclude: nested-list\n')
        Path(self.box, 'nested-list').write_text(f'allow: ^quokka[0-9]$\n{TOKEN}\n')
        Path(self.repo_dir, '.git/info/telonion-words').write_text(
            'sleepy otter\npublish-exact: "private whole line"\nallow: otter den\n')
        payload = json.loads(reveal.term_payload(self.repo_dir))
        self.assertEqual(payload, {'blocked': ['quokka[', '[credential]', 'sleepy otter'],
                                   'permitted': ['^quokka[0-9]$', 'otter den']})
        self.words('first term\ninclude: missing-list\n')
        with self.assertRaises(OSError):
            reveal.term_payload(self.repo_dir)

    def test_an_unreadable_destination_policy_withholds_terms_from_a_previous_page(self):
        self.words('sample word\nallow: sample exception\n')
        self.assertTrue(json.loads(reveal.term_payload(self.repo_dir))['permitted'])
        self.git(self.repo_dir, 'config', 'telonion.destination', 'unreadable rule')
        with self.assertRaises(GitError):
            reveal.term_payload(self.repo_dir)

    def test_private_key_payload_and_secret_assignments_are_masked_in_both_groups(self):
        self.words('-----BEGIN ' + 'PRIVATE KEY-----\nprivate payload\nallow: more private payload\n'
                   '-----END ' + 'PRIVATE KEY-----\nallow: password=' + 'ab12' * 6 + '\nordinary term\n')
        payload = json.loads(reveal.term_payload(self.repo_dir))
        self.assertEqual(payload['blocked'], ['[credential]', '[credential]', '[credential]', 'ordinary term'])
        self.assertEqual(payload['permitted'], ['[credential]', '[credential]'])

    def test_key_block_masking_follows_the_physical_lines_of_each_list(self):
        begin = '-----BEGIN ' + 'PRIVATE KEY-----'
        end = '-----END ' + 'PRIVATE KEY-----'
        self.words(f'# {begin}\nfirst payload\ninclude: nested-list\nallow: second payload\n# {end}\nordinary term\n')
        Path(self.box, 'nested-list').write_text(f'{begin}\nother payload\n{end}\n')
        payload = json.loads(reveal.term_payload(self.repo_dir))
        self.assertEqual(payload['blocked'], ['[credential]'] * 4 + ['ordinary term'])
        self.assertEqual(payload['permitted'], ['[credential]'])

    def test_only_the_native_authentication_signal_releases_data_to_the_child(self):
        for signal in (b'', b'X', b'\x01'):
            script = ('import os, sys\n'
                      f'os.write(1, {signal!r})\n'
                      'os.close(1)\n'
                      'data = sys.stdin.buffer.read()\n'
                      'sys.exit(0 if data == b"synthetic" else 1)\n')
            child = subprocess.Popen([sys.executable, '-c', script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL)
            with patch.object(reveal, 'term_payload', return_value=b'synthetic') as collect:
                reveal.deliver(child, self.repo_dir)
                if signal == b'\x01':
                    collect.assert_called_once_with(self.repo_dir)
                    self.assertEqual(child.returncode, 0)
                else:
                    collect.assert_not_called()

    def test_failed_policy_read_sends_no_partial_payload(self):
        self.words('first term\ninclude: missing-list\n')
        script = ('import os, sys\nos.write(1, b"\\x01")\n'
                  'sys.exit(0 if sys.stdin.buffer.read() == b"" else 1)')
        child = subprocess.Popen([sys.executable, '-c', script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL)
        reveal.deliver(child, self.repo_dir)
        self.assertEqual(child.returncode, 0)

    def test_the_viewer_is_built_again_once_its_files_are_cleared(self):
        built = []

        def compiler(command, **_):
            if '-o' in command:
                built.append(Path(command[-1]))
                built[-1].write_text('#!/bin/sh\n')
                built[-1].chmod(0o700)

        def reveal_terms():
            viewer.open()
            if child := viewer.child:
                child.wait(timeout=10)
            return built[-1]

        viewer = reveal.NativeViewer(self.repo_dir)
        self.addCleanup(viewer.close)
        with patch.object(reveal.subprocess, 'run', compiler):
            binary = reveal_terms()
            self.assertEqual(reveal_terms(), binary, 'a complete viewer is used again')
            for cleared in ('Telonion.app/Contents/MacOS/Telonion', 'Telonion.app', ''):
                with self.subTest(cleared=cleared):
                    earlier, path = binary, binary.parents[3] / cleared
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
                    with patch.object(reveal.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'swiftc')):
                        with self.assertRaises(GitError):
                            viewer.open()
                    binary = reveal_terms()
                    self.assertNotEqual(binary, earlier)
                    self.assertTrue((binary.parents[1] / 'Info.plist').is_file())
                    self.assertFalse(earlier.parents[3].exists(), 'the earlier folder is removed')
                    self.assertEqual(reveal_terms(), binary)
            info = binary.parents[1] / 'Info.plist'
            described = info.read_bytes()
            info.unlink()
            with patch.object(reveal.subprocess, 'run', side_effect=AssertionError('the program is still there')):
                self.assertEqual(reveal_terms(), binary)
            self.assertEqual(info.read_bytes(), described)
        viewer.close()
        self.assertFalse(binary.parents[3].exists())

    @unittest.skipUnless(sys.platform == 'darwin', 'AppKit and LocalAuthentication on macOS')
    def test_native_gate_requires_authentication_and_focus_and_cannot_reopen(self):
        if subprocess.run(['/usr/bin/xcode-select', '-p'], capture_output=True).returncode:
            self.skipTest("Apple's Command Line Tools are not installed")
        main = Path(self.box, 'main.swift')
        main.write_text('''
var gate = RevealGate()
precondition(!gate.beginReading(focused: true))
precondition(!gate.show(focused: true))
gate.authenticate(true)
precondition(!gate.beginReading(focused: true))
precondition(!gate.beginAuthentication(focused: false))
precondition(gate.beginAuthentication(focused: true))
precondition(!gate.beginAuthentication(focused: true))
gate.authenticate(false)
gate.authenticate(true)
precondition(!gate.beginReading(focused: true))
gate = RevealGate()
precondition(gate.beginAuthentication(focused: true))
gate.loseFocus()  // The system authentication panel may be in front.
gate.authenticate(true)
gate.loseFocus()  // AppKit can deliver the panel's focus change after the authentication reply.
precondition(!gate.closed)
precondition(!gate.beginReading(focused: false))
precondition(gate.beginReading(focused: true))
precondition(!gate.beginReading(focused: true))
gate.loseFocus()
precondition(!gate.show(focused: true))
gate = RevealGate()
precondition(gate.beginAuthentication(focused: true))
gate.authenticate(true)
precondition(gate.beginReading(focused: true))
precondition(!gate.show(focused: false))
precondition(!gate.show(focused: true))
gate = RevealGate()
precondition(gate.beginAuthentication(focused: true))
gate.authenticate(true)
precondition(gate.beginReading(focused: true))
precondition(gate.show(focused: true))
gate.loseFocus()
precondition(gate.closed)
gate.authenticate(true)
precondition(!gate.show(focused: true))
''', encoding='utf-8')
        binary = Path(self.box, 'gate-test')
        subprocess.run(['/usr/bin/xcrun', 'swiftc', str(reveal.NATIVE / 'Terms.swift'), str(main), '-o', str(binary)],
                       check=True, capture_output=True, timeout=120)
        subprocess.run([str(binary)], check=True, capture_output=True, timeout=10)

    @unittest.skipUnless(sys.platform == 'darwin' and os.environ.get('TELONION_TEST_WINDOW') == '1',
                         'set TELONION_TEST_WINDOW=1 to present the synthetic native window')
    def test_native_window_returns_to_the_front_displays_terms_and_closes_on_switch(self):
        self.words('sample blocked term\nallow: sample permitted term\n')
        source = Path(self.box, 'source')
        source.mkdir()
        (source / 'Terms.swift').symlink_to(reveal.NATIVE / 'Terms.swift')
        (source / 'main.swift').symlink_to(Path(__file__).resolve().parent / 'native' / 'main.swift')
        with patch.object(reveal, 'NATIVE', source):
            binary = reveal.build_viewer(self.box)
        child = subprocess.Popen([str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, cwd=self.box, env=reveal._environment(),
                                 start_new_session=True)
        reveal.deliver(child, self.repo_dir)
        self.assertEqual(child.returncode, 0, 'the focused native window must display and then clear the test terms')
