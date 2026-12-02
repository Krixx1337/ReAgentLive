"""Which Python runs the ReAgentLive client for fetch and finish, and how. Plain Python: IDA's own Python and
ida_setup.py both use it.

IDA's Python often lacks the client's packages (msgpack), and IDA sets PYTHONHOME and PYTHONPATH for
its own interpreter, which break another one. So a child Python runs with `-E -P` (PYTHON* variables
ignored, no current or script folder on its path; unlike `-I` its user site-packages, where pip --user
puts msgpack, still count) and every PYTHON* variable taken out of its environment, and reaches a
development checkout's client by a bootstrap that puts the checkout's `python/` folder on its path
(never PYTHONPATH, which `-E` ignores).
`probe` proves a command imports the client and msgpack; `find` tries the usual interpreters in order.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / 'python'   # the development checkout's client, if any
PYTHON_ENV = 'REAGENTLIVE_PYTHON'
PROBE_SECONDS = 60
FLAGS = ['-E', '-P']   # see above: isolated from IDA's variables and the current folder, user site kept
# Run the client's CLI as `python -m reagentlive` would, the checkout's folder first on the path.
_BOOT = 'import sys, runpy; sys.path.insert(0, {source!r}); runpy.run_module("reagentlive", run_name="__main__", alter_sys=True)'
_PROBE = ('import json, sys{path}\n'
          'import msgpack, reagentlive, reagentlive.cli\n'
          'print(json.dumps({{"python": sys.version.split()[0], "msgpack": ".".join(map(str, msgpack.version)), '
          '"reagentlive": reagentlive.__file__}}))')


def clean_env(extra=None):
    """This process's environment without any PYTHON* variable (IDA's PYTHONHOME and PYTHONPATH point at
    its own interpreter), output as UTF-8, plus `extra`."""
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith('PYTHON') and key != '__PYVENV_LAUNCHER__'}
    env['PYTHONIOENCODING'] = 'utf-8'
    env.update(extra or {})
    return env


def command(python, source=None):
    """The argv prefix that runs the client's CLI in `python`: `-m reagentlive` when it is installed
    there, else the bootstrap through the `source` folder."""
    if source is None:
        return [str(python), *FLAGS, '-m', 'reagentlive']
    return [str(python), *FLAGS, '-c', _BOOT.format(source=str(source))]


def probe(python, source=None):
    """Whether `python` (with the checkout folder `source`, or installed) imports the client and msgpack,
    run as fetch runs it: {python, msgpack, reagentlive} on success, else {'error': why}."""
    path = '' if source is None else f'; sys.path.insert(0, {str(source)!r})'
    try:
        ran = subprocess.run([str(python), *FLAGS, '-c', _PROBE.format(path=path)], capture_output=True, text=True,
                             encoding='utf-8', errors='replace', timeout=PROBE_SECONDS, env=clean_env())
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'error': f'{python}: {error}'}
    if ran.returncode == 0:
        try:
            return json.loads(ran.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            pass
    lines = (ran.stderr or ran.stdout).strip().splitlines()
    return {'error': lines[-1] if lines else f'exit {ran.returncode}'}


def resolve(python, source=SOURCE):
    """One interpreter checked: {'python', 'command', 'source' (the checkout folder or None), 'checked': the
    probe's answer} when it runs the client (installed first, then through the checkout), else
    {'python', 'error'}."""
    found = probe(python)
    if 'error' not in found:
        return {'python': str(python), 'command': command(python), 'source': None, 'checked': found}
    why = found['error']
    if source is not None and (Path(source) / 'reagentlive' / '__init__.py').is_file():
        found = probe(python, source)
        if 'error' not in found:
            return {'python': str(python), 'command': command(python, source), 'source': str(source),
                    'checked': found}
        why = found['error']
    return {'python': str(python), 'error': why}


def candidates():
    """Interpreters to try, best first, each once: REAGENTLIVE_PYTHON, the Windows launcher's list (newest
    first), then python and python3 on PATH (not the Store's app alias, which may open the Store)."""
    out = []

    def add(path):
        if not path:
            return
        key = os.path.normcase(os.path.abspath(path))
        if key not in (os.path.normcase(os.path.abspath(p)) for p in out) and os.path.isfile(path):
            out.append(path)

    add(os.environ.get(PYTHON_ENV))
    launcher = shutil.which('py')
    if launcher:
        try:
            listed = subprocess.run([launcher, '-0p'], capture_output=True, text=True, timeout=PROBE_SECONDS,
                                    env=clean_env()).stdout
        except (OSError, subprocess.TimeoutExpired):
            listed = ''
        for line in listed.splitlines():
            parts = line.split(None, 1)
            if len(parts) == 2 and parts[1].strip().lower().endswith('.exe'):
                add(parts[1].lstrip('* ').strip())
    for name in ('python', 'python3'):
        path = shutil.which(name)
        if path and 'windowsapps' not in os.path.normcase(path):
            add(path)
    return out


def find(source=SOURCE, tried=None):
    """The first candidate that runs the client (`resolve`'s answer), or None; `tried` (a list) gets
    {python, error} for each one that did not."""
    for python in candidates():
        found = resolve(python, source)
        if 'error' not in found:
            return found
        if tried is not None:
            tried.append(found)
    return None
