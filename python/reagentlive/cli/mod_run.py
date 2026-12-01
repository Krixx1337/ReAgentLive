"""`python -m reagentlive mod run <file>...`: tick mods from a terminal, for a user without an AI.

Each file starts as a mod through the same machinery as `mod_start` (verbs/mods.py), named after its stem
or `--name`. The command stays in the foreground: Ctrl+C (and Ctrl+Break or closing the console, best
effort) stops every mod it started, each with `on_stop()` and a full deadline, as `mod_stop` does. It
prints one JSON object per line:

    {"event": "start", "mod": <mod_start's answer: the row, or {"error": ...}>}
    {"event": "change", "mod": <the row>}    a strike, a restart, turning off (polled from mod_list's rows)
    {"event": "stop", "mod": <mod_stop's row>, "clean": <on_stop ran clean>}
    {"event": "exit", "reason": "interrupted" | "all_off" | "none_started", "code": N}

Exit codes: 0 stopped by the user with every on_stop clean, 1 no mod started, every mod turned off or an
on_stop failed, 2 a usage error (before anything starts).
"""
from __future__ import annotations

import asyncio
import json
import signal
from collections.abc import Callable
from pathlib import Path

from ..verbs.mods import MAX_MODS, NAME

POLL = 1.0   # seconds between mod_list polls
CHANGE_KEYS = ('state', 'strikes', 'restarts', 'last_error', 'on_stop_error')


def plan(files: list[str], names: list[str]) -> list[tuple[str, str]]:
    """(name, file) per mod, or ValueError with what is wrong; nothing has started yet."""
    if len(files) > MAX_MODS:
        raise ValueError(f'mod run: at most {MAX_MODS} mods run at once, got {len(files)} files')
    if names and len(names) != len(files):
        raise ValueError(f'mod run: give --name once per file ({len(files)} files, {len(names)} names) or not at all')
    names = names or [Path(file).stem for file in files]
    for name in names:
        if not NAME.fullmatch(name):
            raise ValueError(f'mod run: a name is 1-32 of A-Z a-z 0-9 _ . -, not {name!r} (give --name)')
    if len(set(names)) != len(names):
        raise ValueError(f'mod run: two mods named alike ({", ".join(names)}): give --name')
    for file in files:
        if not Path(file).is_file():
            raise ValueError(f'mod run: no file {file!r}')
    return list(zip(names, files))


def line(event: str, **fields) -> str:
    return json.dumps({'event': event, **fields}, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
                      default=repr)


def _print(text: str):
    print(text, flush=True)   # a pipe sees each line as it happens


def _report(tools, seen: dict[str, dict], emit):
    """A change line for each mod whose state, strikes, restarts or errors changed since its last line."""
    rows = {row['name']: row for row in tools.mods.list()}
    for name in list(seen):
        row = rows.get(name)
        if row is not None and _changed(seen[name], row):
            emit(line('change', mod=row))
            seen[name] = row


def _changed(old: dict, new: dict) -> bool:
    return any(old.get(key) != new.get(key) for key in CHANGE_KEYS)


async def run(tools, mods: list[tuple[str, str]], *, poll: float | None = None,
              emit: Callable[[str], None] | None = None) -> int:
    """Starts `mods`, reports changes until cancelled or none runs, then stops what it started."""
    poll = POLL if poll is None else poll
    emit = emit or _print
    task = asyncio.current_task()
    restore = _break_cancels(task)
    seen: dict[str, dict] = {}
    try:
        try:
            for name, file in mods:
                answer = await tools.mod_start(name, file=[file])
                doc = json.loads(answer.text)
                emit(line('start', mod=doc))
                if answer.ok:
                    seen[name] = doc
            if not seen:
                emit(line('exit', reason='none_started', code=1))
                return 1
            while True:
                _report(tools, seen, emit)
                if not tools.mods.running():
                    # Their off cleanup (on_stop) finishes before the exit closes the mods.
                    busy = [task for mod in list(tools.mods.mods.values()) for task in mod.busy()]
                    if busy:
                        await asyncio.wait(busy)
                        _report(tools, seen, emit)
                    emit(line('exit', reason='all_off', code=1))
                    return 1
                await asyncio.sleep(poll)
        except asyncio.CancelledError:
            if task is None or not task.uncancel() == 0:
                raise   # someone else's cancel too: not only the user's interrupt
        clean = await _stop_all(tools, emit)
        code = 0 if clean else 1
        emit(line('exit', reason='interrupted', code=code))
        return code
    finally:
        restore()


async def _stop_all(tools, emit) -> bool:
    """Stops every mod this process holds (running ones get on_stop; off ones are forgotten)."""
    names = sorted(tools.mods.mods)
    answers = await asyncio.gather(*(tools.mod_stop(name) for name in names))
    clean = True
    for answer in answers:
        doc = json.loads(answer.text)
        if 'error' in doc:   # the mod was gone already (its own stop or start cleaned it up)
            continue
        clean = clean and answer.ok
        emit(line('stop', mod=doc, clean=answer.ok))
    return clean


def _break_cancels(task) -> Callable[[], None]:
    """Windows: Ctrl+Break and closing the console raise SIGBREAK; cancel the run as Ctrl+C does (asyncio.run
    handles SIGINT itself). Closing the console gives the process a few seconds only: best effort."""
    sig = getattr(signal, 'SIGBREAK', None)
    if sig is None or task is None:
        return lambda: None
    loop = asyncio.get_running_loop()
    fired = []

    def handler(signum, frame):
        if not fired:
            fired.append(signum)
            loop.call_soon_threadsafe(task.cancel)
    try:
        old = signal.signal(sig, handler)
    except ValueError:   # not the main thread
        return lambda: None
    return lambda: signal.signal(sig, old)
