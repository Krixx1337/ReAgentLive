"""One call from an address to decompiled text (fetch), one to start (workspace), one to finish.

`configure(project)` binds the database to an installed workspace's Python client and code helper. Without
one, calls use an explicit Python command or run directly through the client in IDA's Python.

Several agents may share one database (a build's store, reagentlive.ida_store): one IDA worker serves them
all, one call at a time, and they share this package's modules. So nothing here keeps an agent's state in a
module global: the binding and who named what live in the database (database.py), and an agent says who it
is with `agent=` (ida_workspace's token). In a store, fetch copies each save into it, every change is saved
to disk at once, and finish merges only signed names into the host's labels file, under its file lock.
"""
import asyncio
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import client
from . import database
from .database import recorded_console
from .decompile import _target, decompile_to
from .labels import import_labels, user_names, user_rows, write_rows
from .layout_types import _type_this
from .loader import add_saved

_PREFIX_ENV = 'REAGENTLIVE_PREFIX'
_PID_ENV = 'REAGENTLIVE_PID'
_PYTHON_ENV = client.PYTHON_ENV
_DEFAULT_PREFIX = 'reagentlive'
_SOURCE_PYTHON = client.SOURCE

# Keep the interpreters already checked (a fact of the machine, the same for every agent) when
# reagentlive_ida.reload() reloads this module.
if '_CHECKED' not in globals():
    _CHECKED = {}   # interpreter path (or '' for "found") -> resolve()'s answer


class FetchError(RuntimeError):
    """fetch or finish could not complete a v2 call: `refusal` is the v2 error object (kind, message, ...)
    when the agent or code helper refused a call, else None (transport or setup error)."""

    def __init__(self, message, refusal=None):
        super().__init__(message)
        self.refusal = refusal


def _workspace_runtime(project):
    path = project / 'reagentlive.json'
    try:
        record = json.loads(path.read_bytes())
        python = Path(record['python'])
        release = Path(record['runtime_dir'])
        prefix = record['prefix']
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise FetchError(f'Cannot read the installed workspace runtime from {path}: {error}') from error

    venvs = (project / '.reagentlive' / 'venvs').resolve()
    if not python.is_absolute() or venvs not in python.resolve().parents or not python.is_file():
        raise FetchError(f'{path} must name an installed workspace interpreter under {venvs}')
    helper = release / 'bin' / 'reagentlive-code.exe'
    if not release.is_absolute() or release.resolve() not in helper.resolve().parents or not helper.is_file():
        raise FetchError(f'{path} must name a release containing bin/reagentlive-code.exe')
    if not isinstance(prefix, str) or not prefix.strip():
        raise FetchError(f'{path} must name an agent prefix')
    return python, prefix, helper


def configure(project):
    """Bind this database to an installed workspace for fetch and finish (kept in the database, so every
    agent on it and every later session sees it). None clears the binding."""
    if project is None:
        database.keep_project(None)
        return
    project = Path(project).resolve()
    _workspace_runtime(project)
    database.keep_project(str(project))


def _project():
    """The installed workspace the database is bound to, or None (outside IDA too)."""
    try:
        bound = database.recorded_project()
    except ImportError:
        return None
    return Path(bound) if bound else None


def _store_module():
    """reagentlive.ida_store (the client's plain-Python store module, from the install or the sibling
    checkout), or None when neither has it."""
    if importlib.util.find_spec('reagentlive') is None and (_SOURCE_PYTHON / 'reagentlive' / '__init__.py').is_file():
        sys.path.insert(0, str(_SOURCE_PYTHON))
    try:
        from reagentlive import ida_store
    except ImportError:
        return None
    return ida_store


def store():
    """IDA: the store the open database belongs to, {'store', 'mode', 'manifest'}, or None (a database
    outside any store)."""
    try:
        path = database.database_file()
    except ImportError:
        return None
    module = _store_module()
    folder = module.store_of(path) if module else None
    if not folder:
        return None
    manifest = module.read_manifest(folder) or {}
    return {'store': folder, 'mode': manifest.get('mode', 'shared'), 'manifest': manifest}


def _saved():
    """IDA: save the database to disk after a change (database.save_database); False outside IDA too."""
    try:
        return database.save_database()
    except ImportError:
        return False


def _address_text(address):
    """An address as the code helper takes it: '0x..' text from an int or text."""
    if isinstance(address, int) and not isinstance(address, bool):
        return f'{address:#x}'
    text = str(address).strip()
    int(text, 16)  # ValueError for no address.
    return text if text.lower().startswith('0x') else f'0x{text}'


def fetch_calls(addrs, folder, callees=True, depth=1, labels=None):
    """The v2 code calls fetch sends, one `disasm` save per address into `folder`, and the files:
    (calls, paths). `addrs` is one address (an int or '0x..' text) or a list of them. Depth 0 or
    `callees` false: the function alone. `labels` attaches a labels JSONL file to `save.labels`."""
    if isinstance(addrs, (str, int)):
        addrs = [addrs]
    calls, paths = [], []
    for index, address in enumerate(addrs):
        path = os.path.join(folder, f'fetch_{index}.jsonl')
        save = {'file': path}
        if callees and depth:
            save['callees'] = depth
        if labels:
            save['labels'] = labels
        calls.append({'verb': 'disasm', 'args': {'addr': _address_text(address), 'whole': True, 'save': save}})
        paths.append(path)
    return calls, paths


def resolve_target(prefix=None, pid=None, recorded=None):
    """The v2 target `(prefix, pid)`: argument, then `REAGENTLIVE_PREFIX` / `REAGENTLIVE_PID`,
    then the database's recorded metadata, else `('reagentlive', None)`."""
    recorded = recorded or {}
    resolved_prefix = prefix or os.environ.get(_PREFIX_ENV) or recorded.get('prefix') or _DEFAULT_PREFIX
    raw_pid = pid if pid is not None else os.environ.get(_PID_ENV)
    if raw_pid is None or raw_pid == '':
        raw_pid = recorded.get('pid')
    if raw_pid is None or raw_pid == '':
        resolved_pid = None
    elif isinstance(raw_pid, bool):
        raise ValueError(f'pid must be an integer, not {raw_pid!r}')
    else:
        try:
            resolved_pid = int(raw_pid)
        except (TypeError, ValueError) as error:
            raise ValueError(f'pid must be an integer, not {raw_pid!r}') from error
    return resolved_prefix, resolved_pid


def parse_result(text, verb='call'):
    """Parses one v2 JSON result document (from `CodeTools.call` or `python -m reagentlive <verb>`),
    raising `FetchError` with `refusal` attached when the document carries an `error`."""
    doc = None
    stripped = (text or '').strip()
    if stripped:
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                doc = parsed
        except ValueError:
            for line in reversed(stripped.splitlines()):
                line = line.strip()
                if not line.startswith('{'):
                    continue
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict):
                        doc = parsed
                        break
                except ValueError:
                    continue
    if doc is None:
        raise FetchError(f'v2 {verb} returned no JSON result')
    if 'error' in doc:
        error = doc['error'] if isinstance(doc['error'], dict) else {'kind': 'agent', 'message': str(doc['error'])}
        raise FetchError(f"v2 refused {verb}: {error.get('message', error)}", error)
    if 'result' in doc and isinstance(doc['result'], dict):
        return doc['result']
    return {key: value for key, value in doc.items() if key not in ('status', 'notices')}


def _flatten_cli_args(args, prefix=''):
    """Turns a nested code-verb args dict into `python -m reagentlive <verb>` `key=value` tokens."""
    pairs = []
    for key, value in (args or {}).items():
        if value is None:
            continue
        dotted = f'{prefix}.{key}' if prefix else key
        if isinstance(value, dict):
            pairs.extend(_flatten_cli_args(value, dotted))
        elif isinstance(value, bool):
            pairs.append(f'{dotted}={"true" if value else "false"}')
        elif isinstance(value, (int, float)):
            pairs.append(f'{dotted}={value}')
        elif isinstance(value, list):
            pairs.append(f'{dotted}={json.dumps(value, separators=(",", ":"))}')
        else:
            pairs.append(f'{dotted}={value}')
    return pairs


def _recorded_or_none(found=None):
    """recorded_console() with the store manifest's prefix and pid filled in, or None outside IDA and
    any store."""
    try:
        recorded = recorded_console()
    except ImportError:
        recorded = None
    manifest = (found or {}).get('manifest') or {}
    if not manifest:
        return recorded
    recorded = dict(recorded or {})
    for key in ('prefix', 'pid'):
        if manifest.get(key) is not None and not recorded.get(key):
            recorded[key] = manifest[key]
    return recorded


def _direct_ready():
    """Whether this Python (IDA's) can run the client in process: msgpack importable, and the client
    installed or in the sibling source checkout."""
    if importlib.util.find_spec('msgpack') is None:
        return False
    return (importlib.util.find_spec('reagentlive') is not None
            or (_SOURCE_PYTHON / 'reagentlive' / '__init__.py').is_file())


def _import_client():
    """Import the Python client, falling back to the sibling source checkout for development."""
    if importlib.util.find_spec('reagentlive') is None and (_SOURCE_PYTHON / 'reagentlive' / '__init__.py').is_file():
        sys.path.insert(0, str(_SOURCE_PYTHON))
    try:
        from reagentlive.client import Client
        from reagentlive.code import CodeTools
    except ImportError as error:
        raise FetchError(f'cannot import ReAgentLive v2 client in this Python ({error})') from error
    return Client, CodeTools


def _checked(python):
    """resolve()'s answer for one interpreter, kept for the IDA session; raises FetchError when it cannot
    run the client."""
    found = _CHECKED.get(python)
    if found is None:
        found = client.resolve(python, _SOURCE_PYTHON)
        if 'error' in found:
            raise FetchError(f'{python} cannot run the ReAgentLive client: {found["error"]} (install msgpack '
                             f'there, or pass python= another interpreter)')
        _CHECKED[python] = found
    return found


def _found():
    """The first interpreter on this machine that runs the client (client.find), kept for the IDA session;
    raises FetchError naming each one tried."""
    found = _CHECKED.get('')
    if found is None:
        tried = []
        found = client.find(_SOURCE_PYTHON, tried)
        if found is None:
            listed = '; '.join(f"{row['python']}: {row['error']}" for row in tried) or 'none found'
            raise FetchError("no Python runs the ReAgentLive client (it needs msgpack): IDA's lacks it and so "
                             f'does every other one tried ({listed}). Run `python -I ida/ida_setup.py --install`, '
                             'which installs it')
        _CHECKED[''] = found
    return found


def client_python(python=None, recorded=None):
    """How fetch and finish run the client now: {'mode': 'workspace' | 'direct' | 'subprocess', 'python',
    'command'} (no IDA needed). Raises FetchError when nothing can run it."""
    project = _project()
    if project is not None:
        command, _, _ = _workspace_runtime(project)
        return {'mode': 'workspace', 'python': str(command), 'command': [str(command), '-I', '-m', 'reagentlive']}
    chosen = python or os.environ.get(_PYTHON_ENV) or (recorded or {}).get('python')
    if isinstance(chosen, (list, tuple)):
        return {'mode': 'subprocess', 'python': str(chosen[0]), 'command': list(chosen)}
    if chosen:
        found = _checked(str(chosen))
    elif _direct_ready():
        return {'mode': 'direct', 'python': sys.executable, 'command': None}
    else:
        found = _found()
    return {'mode': 'subprocess', 'python': found['python'], 'command': found['command']}


def _run_async(coro):
    """Runs `coro` on a fresh event loop, using a worker thread if this thread already runs one."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _run_direct(calls, *, prefix, pid, timeout):
    """Runs `calls` ([{verb, args}]) over one in-process v2 `Client` + `CodeTools` session."""
    Client, CodeTools = _import_client()

    async def go():
        async with Client(prefix, pid) as client:
            code = CodeTools(client)
            try:
                results = []
                for call in calls:
                    answer = await code.call(call['verb'], call.get('args') or {}, timeout=timeout, max_chars=0)
                    results.append(parse_result(answer.text, call['verb']))
                return results
            finally:
                await code.close()

    return _run_async(go())


def _run_subprocess(command, calls, *, prefix, pid, timeout, helper=None):
    """Runs `calls` ([{verb, args}]) through an isolated Python executable
    or custom command list (`command`), one v2 CLI invocation per call."""
    base = list(command)
    env = client.clean_env({'REAGENTLIVE_CODE': str(helper)} if helper is not None else None)

    results = []
    for call in calls:
        verb = call['verb']
        argv = base + [verb, '--prefix', prefix, '--log', '', '--max-chars', '0']
        if pid is not None:
            argv += ['--pid', str(pid)]
        if timeout is not None:
            argv += ['--timeout', str(timeout)]
        argv += _flatten_cli_args(call.get('args') or {})
        try:
            ran = subprocess.run(argv, capture_output=True, text=True, encoding='utf-8', errors='replace',
                                 timeout=timeout + 30 if timeout is not None else None, env=env)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise FetchError(f'v2 {verb} ({base[0]}): {error}') from error
        try:
            results.append(parse_result(ran.stdout, verb))
        except FetchError as error:
            if not ran.stdout.strip() and ran.stderr.strip():
                raise FetchError(f'{error}; stderr: {ran.stderr.strip()[-400:]}', error.refusal) from None
            raise
    return results


def run_calls(calls, *, prefix=None, pid=None, python=None, timeout=120, recorded=None):
    """Run calls with the configured workspace, the caller's interpreter (python=, REAGENTLIVE_PYTHON or the
    recorded one: an interpreter path, checked once, or a whole argv list used as given), IDA's own Python
    when it has the client and msgpack, else the first interpreter on this machine that runs the client."""
    helper = None
    project = _project()
    if project is not None:
        if python is not None:
            raise FetchError('Clear the workspace with configure(None) before overriding python=')
        _, workspace_prefix, helper = _workspace_runtime(project)
        prefix = prefix or workspace_prefix
    resolved_prefix, resolved_pid = resolve_target(prefix, pid, recorded)
    how = client_python(python, recorded)
    if how['mode'] == 'direct':
        return _run_direct(calls, prefix=resolved_prefix, pid=resolved_pid, timeout=timeout)
    return _run_subprocess(how['command'], calls, prefix=resolved_prefix, pid=resolved_pid, timeout=timeout,
                           helper=helper)


def _keep_save(found, path, notices, agent=None):
    """Copy a save into the database's store (add_save under the store lock): True. On a lock not taken,
    a private copy and a notice: False."""
    module = _store_module()
    try:
        module.add_save(found['store'], path, name=f'{agent}-{os.path.basename(path)}' if agent else None)
        return True
    except module.LockTimeout as error:
        kept = module.private_copy(path)
        notices.append(f'store busy ({error}): this save is kept privately at {kept}, not in the store; '
                       'the database has it all the same')
        return False


def fetch(addrs, callees=True, depth=1, decompile_dir=None, grep=None, timeout=120, *,
          prefix=None, pid=None, python=None, labels=None, full=False, agent=None):
    """IDA: save the functions at `addrs` from the live process through ReAgentLive v2 and add them
    to the open database in one call: runs one `disasm` save per address (`save.callees` = `depth`,
    0..3; 0 or `callees` false: the function alone; `labels`, a labels file, into `save.labels`:
    by default a store's first host labels file), then `add_saved` for each file, then with
    `decompile_dir` `decompile_to` every saved function (`grep` as `decompile_to` takes it). In a
    store each save is copied into it (named after `agent`, who fetched it) and the database saved to
    disk.

    Returns {'functions': ['0x..' every saved function], 'counts': {'skipped' (the helper's skipped
    rows), 'added', 'joined', 'cut', 'stubs_replaced', 'this_skipped', 'bodies_named' (add_saved's,
    over every file)}, 'types', 'this_typed', 'decompiled': decompile_to's summaries, 'client': how the
    client ran (client_python), 'seconds': {'client', 'load', 'decompile'}}, plus 'stored' (saves
    copied into the store) in a store and 'notices' (the code tools' own: a snapshot copied, holes filled
    in; a store's) when any; `full` adds each of the counted lists under its
    own key. Raises FetchError with the v2 refusal attached, SaveError when a file does not load."""
    if not 0 <= depth <= 3:
        raise ValueError('depth is 0..3 (0: the function alone, no callees)')
    found = store()
    recorded = _recorded_or_none(found)
    if labels is None and found:
        listed = [path for path in found['manifest'].get('labels') or [] if os.path.isfile(path)]
        labels = listed[0] if listed else None   # a host file not made yet names nothing
    folder = tempfile.mkdtemp(prefix='reagentlive-fetch-')
    try:
        calls, paths = fetch_calls(addrs, folder, callees, depth, labels=labels)
        started = time.perf_counter()
        results = run_calls(calls, prefix=prefix, pid=pid, python=python, timeout=timeout, recorded=recorded)
        seconds = {'client': round(time.perf_counter() - started, 3)}
        out = {'functions': [], 'skipped': [], 'added': [], 'joined': [], 'cut': [], 'stubs_replaced': [],
               'types': 0, 'this_typed': 0, 'this_skipped': [], 'bodies_named': []}
        notices, stored = [], 0
        started = time.perf_counter()
        for path, result in zip(paths, results):
            loaded = add_saved(path)
            for key in ('added', 'joined', 'cut', 'stubs_replaced', 'this_skipped', 'bodies_named'):
                out[key] += loaded.get(key, [])
            out['types'] += loaded.get('types', 0)
            out['this_typed'] += loaded.get('this_typed', 0)
            saved = [one['start'] for one in result.get('functions', [])] or [result.get('address')]
            out['functions'] += [start for start in saved if start and start not in out['functions']]
            out['skipped'] += result.get('skipped', [])
            notices += [note for note in result.get('notices') or [] if note not in notices]
            if found and _keep_save(found, path, notices, agent):
                stored += 1
        if found:
            _saved()
            out['stored'] = stored
        if found or notices:
            out['notices'] = notices
        seconds['load'] = round(time.perf_counter() - started, 3)
        if decompile_dir:
            started = time.perf_counter()
            out['decompiled'] = decompile_to([int(start, 16) for start in out['functions']], decompile_dir, grep)
            seconds['decompile'] = round(time.perf_counter() - started, 3)
        out['seconds'] = seconds
        how = client_python(python, recorded)
        out['client'] = {'mode': how['mode'], 'python': how['python']}
        listed = ('skipped', 'added', 'joined', 'cut', 'stubs_replaced', 'this_skipped', 'bodies_named')
        out['counts'] = {key: len(out[key]) for key in listed}
        if not full:
            for key in listed:
                del out[key]
        return out
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def name_plan(current, user, owner, new_name, agent):
    """What name does at a function: 'same' (named so already), 'name', or 'conflict' when another's name
    is there: a user-given name that differs and that this agent did not give (`owner`, the agent the
    database recorded for it; no agent given: every user-given name is another's). Plain Python."""
    if current == new_name:
        return 'same'
    if user and current and not (agent and owner == agent):
        return 'conflict'
    return 'name'


def untyped_why(new_name, reasons):
    """Why name left `this` untyped, or None when there is nothing to say: a plain name (no
    `Class::Method`) is not a method, and `Class_Method` is one only when a type matched. Plain Python."""
    if reasons:
        return reasons[0]
    if '::' in new_name:
        head = new_name.rsplit('::', 1)[0]
        return f'{head}: no local struct type of that name (import_layouts declares the saved layouts)'
    return None


def name(target, new_name, agent=None):
    """IDA: name the function holding `target` (an address, '0x..' text or a name) `new_name` as
    yours (finish signs it), then type its first argument `Class *this` when the name is
    `Class::Method` or `Class_Method` of a local struct type (a save's layouts, import_layouts): one
    call for a function found by hand, such as a native function an exec thunk reaches through its
    vtable. In a shared database, `agent` (your ida_workspace token) says who you are: a name another
    agent (or a person) gave stays, yours goes into a comment beside it and the answer says so
    ('conflict'). Returns {'address', 'name', 'typed', 'why' when a method was left untyped, 'conflict'
    when kept}."""
    ea, why = _target(target)
    if why:
        raise ValueError(why)
    import ida_bytes
    import ida_name

    current = ida_name.get_name(ea) or ''
    flags = ida_bytes.get_flags(ea)
    user = ida_bytes.has_user_name(flags) and not ida_bytes.has_auto_name(flags)
    owner = database.namers().get(ea)
    plan = name_plan(current, user, owner, new_name, agent)
    if plan == 'conflict':
        text = f'reagentlive: {agent or "an agent"} would name this {new_name}'
        old = ida_bytes.get_cmt(ea, False) or ''
        if text not in old:
            ida_bytes.set_cmt(ea, f'{old}\n{text}' if old else text, False)
            _saved()
        return {'address': f'{ea:#x}', 'name': current, 'typed': False,
                'conflict': {'kept': current, 'by': owner or 'a person or an agent without agent=',
                             'yours': new_name, 'note': 'kept as a comment; rl.finish does not write it'}}
    if plan == 'name' and not ida_name.set_name(ea, new_name, ida_name.SN_NOCHECK | ida_name.SN_NOWARN):
        raise ValueError(f'IDA refused the name {new_name!r} at {ea:#x} (taken at another address?)')
    if agent and (plan == 'name' or not owner):   # the same name again keeps whoever gave it first
        database.keep_namer(ea, agent)
    typed = _type_this([(ea, new_name)])
    _saved()
    out = {'address': f'{ea:#x}', 'name': new_name, 'typed': bool(typed['typed'])}
    if not out['typed']:
        why = untyped_why(new_name, typed['skipped'] + [f'{label}: no decompiler' for _, label in typed['left']])
        if why:
            out['why'] = why
    return out


# --- One call to start, one to finish ---------------------------------------

def workspace_files(recorded, found=None):
    """The labels files recorded on the database, each once: derived names, then user names, then a
    store's host labels files."""
    files = []
    for path in [(recorded or {}).get(key) for key in ('labels', 'names')] + \
            list(((found or {}).get('manifest') or {}).get('labels') or []):
        if path and path not in files:
            files.append(path)
    return files


def workspace(files=None):
    """IDA: start work in an open database: import_labels from `files` (by default any labels files
    recorded on the database or its store). Returns import_labels' counts plus 'prefix' and 'files'."""
    found = store()
    recorded = _recorded_or_none(found)
    files = [files] if isinstance(files, str) else files or workspace_files(recorded, found)
    if not files:
        raise ValueError('no labels files: this database has no recorded labels files, so pass files=')
    counts = import_labels(files) or {}
    _saved()
    resolved_prefix, _ = resolve_target(recorded=recorded)
    return {**counts, 'prefix': resolved_prefix, 'files': files}


def sign_summary(result):
    """finish's summary of a labels-sign result: its counts and file, and the rows left unsigned
    as 'name: why'."""
    out = {key: result.get(key, 0) for key in ('signed', 'unsigned', 'skipped', 'failed_before')}
    out['path'] = result.get('path')
    out['unsigned_rows'] = [f"{row['name']}: {row.get('reason', 'no reason given')}"
                            for row in result.get('rows', []) if row.get('status') == 'unsigned']
    return out


def signed_rows(lines):
    """The rows of a signed names file split: (rows with a signature, rows without one). Plain Python."""
    signed, unsigned = [], []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            (signed if 'sig' in row else unsigned).append(row)
    return signed, unsigned


def finish(names_file=None, timeout=300, *, prefix=None, pid=None, python=None, agent=None):
    """IDA: finish work: your names (with `agent`, the ones that agent gave through rl.name; else every
    name a person gave) into a private names file, v2 `labels-sign` on it (reads the target snapshot,
    writes only that file), then only the signed rows merged into `names_file` under its file lock:
    a name whose signature fails is reported in 'unsigned_rows', not written. `names_file` defaults to
    a shared store's first host labels file, a fresh store's own names.jsonl (nothing goes back), else
    the names file recorded on the database. When the lock is not taken in time the signed rows stay
    in the private file ('pending') and the answer says so.
    Returns {'exported', 'written', 'path', 'signed', 'unsigned', 'skipped', 'failed_before',
    'unsigned_rows': ['name: why'], 'pending' when not merged}."""
    found = store()
    recorded = _recorded_or_none(found)
    manifest = (found or {}).get('manifest') or {}
    if not names_file and found:
        listed = manifest.get('labels') or []
        if found['mode'] == 'fresh' or not listed:
            names_file = os.path.join(found['store'], 'names.jsonl')
        else:
            names_file = listed[0]
    names_file = names_file or (recorded or {}).get('names')
    if not names_file:
        raise ValueError('no names file: this database has no recorded names file, so pass names_file=')
    mine = None
    if agent:
        mine = {ea for ea, who in database.namers().items() if who == agent}
    build, names = user_names(mine)
    if not build:
        raise ValueError('names not exported: this database has no PE header and is no save')
    rows = user_rows(names, build)
    folder = tempfile.mkdtemp(prefix='reagentlive-finish-')
    private = os.path.join(folder, f'names-{agent or "all"}.jsonl')
    write_rows(private, rows, build)
    result = run_calls([{'verb': 'labels-sign', 'args': {'file': private}}],
                       prefix=prefix, pid=pid, python=python, timeout=timeout, recorded=recorded)[0]
    out = {'exported': len(rows), **sign_summary(result), 'path': names_file}
    with open(private, encoding='utf-8') as handle:
        signed, _ = signed_rows(handle.read().splitlines())
    module = _store_module()
    failures = (OSError,) if module is None else (OSError, module.LockTimeout)
    try:
        if module is None:
            write_rows(names_file, signed, build)
        else:
            root = module.lock_root(found['store'], manifest) if found else None
            with module.labels_lock(names_file, root):
                write_rows(names_file, signed, build)
        out['written'] = len(signed)
        shutil.rmtree(folder, ignore_errors=True)
    except failures as error:  # Keep the signed rows, say where.
        out['written'] = 0
        out['pending'] = private
        out['why'] = f'{names_file} not written ({error}): the signed rows wait in {private}; merge them later'
    print(f"ReAgentLive finish: {len(rows)} names exported, {out['signed']} signed, {out['unsigned']} unsigned, "
          f"{out['written']} written ({names_file})")
    return out
