#!/usr/bin/env python3
"""Reproducible synthetic Telonion benchmarks; no repositories or policy outside the temporary directory are read."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import tracemalloc


def git(repo, *args, env=None):
    subprocess.run(['git', '-C', str(repo), *args], check=True, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)


def commit(repo, files, message, env):
    for name, body in files.items():
        path = Path(repo, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            path.write_bytes(body)
        else:
            path.write_text(body)
    git(repo, 'add', '-A', env=env)
    git(repo, 'commit', '-qm', message, env=env)
    return subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True, env=env).strip()


def scenario(repo, name, env):
    if name == 'ordinary':
        base = commit(repo, {'notes.txt': 'first\n'}, 'first', env)
        commit(repo, {'notes.txt': 'first\nsecond\n', 'new.txt': 'new\n'}, 'second', env)
        return ['HEAD'], [base]
    if name == 'first-push':
        commit(repo, {'notes.txt': 'first\n'}, 'first', env)
        return ['HEAD'], []
    if name == 'history':
        for number in range(24):
            commit(repo, {f'notes-{number}.txt': f'entry {number}\n'}, f'commit {number}', env)
        return ['HEAD'], []
    if name == 'minified':
        base = commit(repo, {'notes.txt': 'first\n'}, 'first', env)
        commit(repo, {'bundle.js': 'x' * (1024 * 1024) + '\n'}, 'minified', env)
        return ['HEAD'], [base]
    if name == 'mixed-binary':
        base = commit(repo, {'notes.txt': 'first\n'}, 'first', env)
        files = {f'asset-{number}.bin': bytes((number, 0, 255)) + bytes(range(256)) * 192 for number in range(6)}
        files['readable.txt'] = 'ordinary text\n'
        commit(repo, files, 'mixed', env)
        return ['HEAD'], [base]
    if name == 'annotated-tags':
        commit(repo, {'notes.txt': 'release\n'}, 'release', env)
        for number in range(40):
            git(repo, 'tag', '-a', f'v{number}', '-m', f'release {number}', env=env)
        return ['HEAD'], []
    raise ValueError(name)


def measure(function):
    tracemalloc.start()
    began = time.perf_counter()
    value = function()
    elapsed = time.perf_counter() - began
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return value, elapsed, peak


def address_results(scan):
    clean = scan.cleaner(None)
    results = []
    for size in (1024, 2048, 4096, 8192, 16384):
        text = ('a@a' * ((size + 2) // 3))[:size]
        masked, seconds, peak = measure(lambda text=text: clean(text))
        results.append(dict(scenario='address', bytes=len(text), seconds=seconds, peak_memory=peak,
                            counts={'characters': len(masked)}, decision='passed'))
    return results


def git_results(scan, source):
    results = []
    real_git = shutil.which('git')
    for name in ('ordinary', 'first-push', 'history', 'minified', 'mixed-binary', 'annotated-tags'):
        with tempfile.TemporaryDirectory(prefix='telonion-benchmark-') as folder:
            root = Path(folder)
            repo = root / 'repo'
            repo.mkdir()
            words = root / 'words'
            words.write_text('private-term-not-present\n')
            home = root / 'home'
            home.mkdir()
            env = dict(os.environ, HOME=str(home), TELONION_WORDS=str(words), GIT_CONFIG_NOSYSTEM='1',
                       GIT_CONFIG_GLOBAL=str(root / 'gitconfig'))
            git(repo, 'init', '-qb', 'main', env=env)
            for key, value in (('user.name', 'Benchmark'), ('user.email', 'benchmark@example.invalid'),
                               ('commit.gpgsign', 'false')):
                git(repo, 'config', key, value, env=env)
            tips, stop = scenario(repo, name, env)
            tools = root / 'tools'
            tools.mkdir()
            calls = root / 'git-calls'
            shim = tools / 'git'
            shim.write_text(f'#!/bin/sh\nprintf x >> "{calls}"\nexec "{real_git}" "$@"\n')
            shim.chmod(0o700)
            env['PATH'] = str(tools) + os.pathsep + env.get('PATH', os.defpath)
            words_loaded = scan.Words.read(str(words))

            def inspect():
                return scan.read_push(str(repo), tips, stop, words_loaded)

            saved = os.environ.copy()
            try:
                os.environ.update(env)
                reading, seconds, peak = measure(inspect)
            finally:
                os.environ.clear()
                os.environ.update(saved)
            counts = dict(commits=reading['commits'], added_lines=reading['lines'], new_paths=reading['files'],
                          opaque_files=len(reading['opaque']),
                          findings=len(reading['private']) + len(reading['credentials']) + len(reading['code']))
            results.append(dict(scenario=name, seconds=seconds, peak_memory=peak,
                                git_subprocesses=len(calls.read_text()), counts=counts,
                                decision='held' if counts['findings'] else 'passed'))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', default=str(Path(__file__).resolve().parents[1]), help='Telonion source tree to measure')
    parser.add_argument('--output', help='write JSON here instead of stdout')
    args = parser.parse_args()
    source = str(Path(args.source).resolve())
    sys.path.insert(0, source)
    from telonion import scan
    records = address_results(scan) + git_results(scan, source)
    document = dict(version=1, python=sys.version.split()[0], results=records)
    rendered = json.dumps(document, indent=2, sort_keys=True) + '\n'
    if args.output:
        Path(args.output).write_text(rendered)
    else:
        print(rendered, end='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
