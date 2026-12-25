#!/usr/bin/env python3
"""Every fast check of the repo, at the same time: the ones .github/workflows/check.yml runs.

Usage: scripts/check.py [-v] [filter]...

Prints the checks that fail, with their output, and the slowest ones (-v: all of them). With
filters, only the checks whose name contains one of them run (scripts/check.py essential). Each
test method is its own process, so a slow one never holds up the rest.
"""
import concurrent.futures
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / 'scripts/tests'
sys.dont_write_bytecode = True


def tracked(pattern):
    # New files count too, before they are added.
    listed = subprocess.run(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard', pattern],
                            cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return sorted(name for name in set(listed.split('\0')) if name and (ROOT / name).is_file())


def methods(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from methods(test)
        else:
            yield test.id()


def checks(temp):
    """(name, commands): the commands of a check run in order, the checks in any order."""
    shell, python = tracked('*.sh'), tracked('*.py')
    yield 'shell syntax', [['bash', '-n', name] for name in shell]
    yield 'shellcheck', [['shellcheck', '--severity=error', '--shell=bash', *shell]]
    yield 'python syntax', [[sys.executable, '-c', 'import sys\nfor name in sys.argv[1:]:\n'
                             '    compile(open(name, encoding="utf-8").read(), name, "exec")', *python]]
    yield 'json', [[sys.executable, '-c', 'import json, sys\nfor name in sys.argv[1:]:\n    try:\n'
                    '        json.load(open(name, encoding="utf-8"))\n    except ValueError as error:\n'
                    '        sys.exit(f"{name}: {error}")', *tracked('*.json')]]
    yield 'patches', [[sys.executable, 'scripts/check_patches.py'],
                      [sys.executable, 'scripts/check_patches.py', *tracked('*.patch')]]
    pacer = str(Path(temp) / 'test-dex-pacer')
    yield 'dex pacer', [['cc', '-Wall', '-Wextra', '-Werror', 'scripts/tests/test_dex_pacer.c', '-o', pacer], [pacer]]

    sys.path.insert(0, str(ROOT))
    for path in sorted(TESTS.glob('test_*.py')):
        if 'unittest.main()' not in path.read_text(encoding='utf-8'):
            yield path.stem, [[sys.executable, str(path)]]
            continue
        loader = unittest.TestLoader()
        names = list(methods(loader.loadTestsFromName(f'scripts.tests.{path.stem}')))
        if loader.errors or not names:
            sys.exit(f'{path.name} has no tests to load\n' + '\n'.join(loader.errors))
        for name in names:
            yield name.removeprefix('scripts.tests.'), [[sys.executable, '-m', 'unittest', name]]


def run(name, commands):
    start = time.monotonic()
    if name == 'shellcheck' and not shutil.which('shellcheck') and not os.environ.get('CI'):
        return name, None, 'not installed here, so only CI runs it', 0
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    for command in commands:
        try:
            result = subprocess.run(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
        except OSError as error:
            return name, False, str(error), time.monotonic() - start
        if result.returncode:
            return name, False, result.stdout, time.monotonic() - start
    return name, True, '', time.monotonic() - start


def main():
    verbose = '-v' in sys.argv[1:]
    filters = [word for word in sys.argv[1:] if word != '-v']
    start = time.monotonic()
    results = []
    with tempfile.TemporaryDirectory(prefix='onigiri-check-') as temp:
        todo = [check for check in checks(temp) if not filters or any(word in check[0] for word in filters)]
        if not todo:
            sys.exit(f'No check matches: {" ".join(filters)}')
        # Half the threads: builds share the machine, and each check starts processes itself.
        with concurrent.futures.ThreadPoolExecutor(max(4, (os.cpu_count() or 4) // 2)) as pool:
            for done in concurrent.futures.as_completed([pool.submit(run, *check) for check in todo]):
                results.append(done.result())
                name, passed, output, seconds = results[-1]
                if passed is None:
                    print(f'SKIP {name}: {output}', flush=True)
                elif not passed:
                    print(f'FAIL {name}\n{output.rstrip()}\n', flush=True)
                elif verbose:
                    print(f'ok   {seconds:5.1f}s {name}', flush=True)
    if not verbose:
        slowest = sorted(results, key=lambda result: -result[3])[:3]
        print('Slowest: ' + ', '.join(f'{name} {seconds:.1f}s' for name, _, _, seconds in slowest))
    passed, failed, skipped = (sum(result[1] is state for result in results) for state in (True, False, None))
    print(f'{passed} passed, {failed} failed, {skipped} skipped in {time.monotonic() - start:.1f}s')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
