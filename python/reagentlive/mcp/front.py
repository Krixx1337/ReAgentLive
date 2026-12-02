"""The MCP server's front: owns the client's stdio session and forwards it, line by line, to a worker process
(`python -m reagentlive mcp ... --worker`, the server proper), which it restarts when the Python or the host
config changes.

Design and rejected alternatives: the private ADR "the MCP server reloads its Python". In short:

- each newline-delimited JSON-RPC message is forwarded verbatim; the front parses it only to keep the
  client's protocol era (a handshake client's `initialize` is replayed to a new worker; an envelope
  client's envelope rides on the front's own requests), track requests in flight, answer `reload` itself
  (and list it in `tools/list`), and note the session names `tools/call` uses;
- a change on disk (`identity.code_files`: the Python and the host config; polled by stat key every `POLL` s,
  settled `SETTLE` s) reloads the worker once no call is in flight and it runs no mod; `reload` reloads now;
  a worker that exits is started again by the next message;
- a call sent to a worker that then stops fails (`agent`, "reloading ..."), never re-sent; a call that
  arrives while a worker starts waits for it;
- the old worker gets end of file on stdin: it stops its mods (`on_stop`) and the code helper, then exits.

The front runs only this file, `runtime` and `identity` (`identity.FRONT_FILES`; the CLI's start imports more,
unused here), so it seldom needs a reload itself; `status` says when it does (`code.front_stale`).
"""
from __future__ import annotations

import asyncio
import collections
import json
import os
import subprocess
import sys
import threading
import time

from .. import identity, runtime

POLL = 1.0             # seconds between looks at the files' stat keys
SETTLE = 0.5           # seconds the files stay unchanged before a reload (an editor saves several)
MODS_RECHECK = 5.0     # seconds between asking a worker with mods running whether they stopped
START_WAIT = 60.0      # seconds for a new worker to answer initialize
STOP_WAIT = 8.0        # seconds for an old worker to stop its mods and exit before it is killed
LINE_LIMIT = 1 << 29   # the longest line a worker may send (a result with max_chars 0)
STDERR_LINES = 30
INTERNAL = 'rl-front-'
# The 2026-07-28 per-request envelope: a request whose params._meta holds this key opens a worker connection in
# that era, anything else (initialize first) in the handshake era. The worker decides on its first request and
# refuses the other era after, so the front's own requests carry the client's envelope, and none is sent before
# the client's first request has set the era.
ENVELOPE_KEY = 'io.modelcontextprotocol/protocolVersion'
ENVELOPE_PREFIX = 'io.modelcontextprotocol/'

RELOAD_TOOL = {
    'name': 'reload',
    'description': ("Restarts this server's Python (its tools, verbs and renderer) from the files on disk; "
                    'automatic on a change unless a call or a tick mod is running. Ends running tick mods '
                    '(on_stop runs), the code helper and named sessions; calls still running fail. Answers the '
                    "loaded code's identity and whether the tool list changed."),
    'inputSchema': {'type': 'object', 'additionalProperties': False, 'properties': {}},
    'annotations': {'readOnlyHint': False, 'destructiveHint': False},
}


def tool_error(kind: str, message: str) -> dict:
    """A tool result as the server's own failures read: one JSON document with `error`."""
    text = json.dumps({'error': {'kind': kind, 'message': message}}, ensure_ascii=False, separators=(',', ':'))
    return {'content': [{'type': 'text', 'text': text}], 'isError': True}


def tool_names(tools: list) -> list[str]:
    return sorted(tool.get('name') for tool in tools if isinstance(tool, dict) and isinstance(tool.get('name'), str))


def with_note(message: dict, changed: dict) -> bool:
    """`tools_changed` added to a tool call's JSON document; False when the answer is not one."""
    try:
        content = message['result']['content'][0]
        document = json.loads(content['text'])
    except (KeyError, IndexError, TypeError, ValueError):
        return False
    if not isinstance(document, dict):
        return False
    document['tools_changed'] = changed
    content['text'] = json.dumps(document, ensure_ascii=False, separators=(',', ':'))
    return True


class StartFailed(Exception):
    pass


class Worker:
    """One worker process and what it owes: requests sent to it, answers the front waits for."""

    def __init__(self, process: asyncio.subprocess.Process, stamp: tuple, files: dict):
        self.process = process
        self.stamp, self.files = stamp, files      # the Python it was started on
        self.internal: dict[str, asyncio.Future] = {}
        self.stderr: collections.deque[str] = collections.deque(maxlen=STDERR_LINES)
        self.retired = False
        self.gone = asyncio.Event()

    def said(self) -> str:
        return ' / '.join(line for line in self.stderr if line.strip())[-3000:] or 'nothing on stderr'


class Front:
    def __init__(self, worker_command: list[str], *, project: str | None = None, poll: float = POLL,
                 settle: float = SETTLE, out=None):
        self.command, self.project = worker_command, project
        self.poll, self.settle = poll, settle
        self.out = out or sys.stdout.buffer
        self.worker: Worker | None = None
        self.starting: asyncio.Task | None = None
        self.pending: dict = {}           # client request id -> method, sent to the current worker
        self.backlog: list[bytes] = []    # client lines waiting for a worker
        self.initialize: dict | None = None   # the client's initialize request
        self.initialized = False          # the client sent notifications/initialized
        self.tools: list | None = None    # the worker's last tool list, as the client got it
        self.client_tools: list | None = None   # the tool names the client last listed
        self.tools_told: tuple | None = None    # the change last noted in a call's answer
        self.calls: dict = {}             # client request id -> tool name, for tools/call
        self.sessions: set[str] = set()   # named by the client's calls
        self.next_internal = 0
        self.handshaken = False           # the client's initialize was answered: replay it to new workers
        self.era: str | None = None       # 'handshake' or 'envelope', from the client's first request
        self.envelope: dict = {}          # the client's last envelope keys, for the front's own requests
        self.started = 0                  # workers started
        self.restart_why = ''             # why the last worker stopped: the new one's lost-session notice
        self.failure: str | None = None   # why the last start failed
        self.reloading = False
        self.mods_block: tuple | None = None   # the files' stamp a reload waits on while mods run
        self.front_files = identity.digest(identity.snapshot([identity.PACKAGE / name
                                                              for name in identity.FRONT_FILES]))
        self.mods_checked = 0.0

    # Output to the client
    def send(self, message: dict | bytes):
        data = message if isinstance(message, bytes) else (json.dumps(message, ensure_ascii=False,
                                                                       separators=(',', ':')).encode() + b'\n')
        self.out.write(data)
        self.out.flush()

    def answer(self, request_id, result: dict):
        self.send({'jsonrpc': '2.0', 'id': request_id, 'result': result})

    def fail(self, request_id, method: str, message: str, kind: str = 'agent'):
        if method == 'tools/call':
            self.answer(request_id, tool_error(kind, message))
        else:
            self.send({'jsonrpc': '2.0', 'id': request_id, 'error': {'code': -32603, 'message': message}})

    # The worker
    def _files(self) -> list:
        return identity.code_files(self.project)

    async def _spawn(self) -> Worker:
        files = self._files()
        stamp = identity.stamp(files)
        env = dict(os.environ, REAGENTLIVE_FRONT=self.front_files)
        if self.started and self.sessions:
            env['REAGENTLIVE_LOST_SESSIONS'] = json.dumps({'sessions': sorted(self.sessions),
                                                           'why': self.restart_why})
        self.started += 1
        process = await asyncio.create_subprocess_exec(
            *self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
            limit=LINE_LIMIT, creationflags=subprocess.CREATE_NO_WINDOW)
        worker = Worker(process, stamp, identity.snapshot(files))
        asyncio.ensure_future(self._read(worker))
        asyncio.ensure_future(self._read_stderr(worker))
        return worker

    async def _read_stderr(self, worker: Worker):
        while line := await worker.process.stderr.readline():
            text = line.decode('utf-8', 'replace').rstrip()
            worker.stderr.append(text)
            try:
                sys.stderr.write(text + '\n')
                sys.stderr.flush()
            except (OSError, ValueError):
                pass

    async def _read(self, worker: Worker):
        try:
            while line := await worker.process.stdout.readline():
                if not worker.retired:
                    self._from_worker(worker, line)
        except (OSError, ValueError, asyncio.LimitOverrunError) as error:
            worker.stderr.append(f'the front could not read the worker: {error}')
        await worker.process.wait()
        worker.gone.set()
        for future in worker.internal.values():
            if not future.done():
                future.set_exception(StartFailed(f'the worker exited (code {worker.process.returncode}): '
                                                 f'{worker.said()}'))
        if self.worker is worker:   # it died on its own: what it owed fails; the next message starts another
            self.worker = None
            self.restart_why = "the server's worker process exited, so its connection closed"
            self._fail_pending(f'the server\'s worker process exited (code {worker.process.returncode}: '
                               f'{worker.said()}); call again (it restarts)')

    def _from_worker(self, worker: Worker, line: bytes):
        try:
            message = json.loads(line)
        except ValueError:
            message = None
        if not isinstance(message, dict) or message.get('jsonrpc') != '2.0':   # a usage error's document, say
            worker.stderr.append(line.decode('utf-8', 'replace').rstrip())
            return
        request_id = message.get('id')
        if 'method' not in message and isinstance(request_id, str) and request_id.startswith(INTERNAL):
            future = worker.internal.pop(request_id, None)
            if future is not None and not future.done():
                future.set_result(message)
            return
        if 'method' not in message and request_id in self.pending:
            method = self.pending.pop(request_id)
            if method == 'initialize' and 'result' in message:
                self.handshaken = True
            if method == 'tools/list' and isinstance(message.get('result'), dict):
                tools = message['result'].get('tools')
                if isinstance(tools, list):
                    self.tools = tools
                    self.client_tools = tool_names(tools)
                    message['result']['tools'] = tools + [RELOAD_TOOL]
                    self.send(message)
                    return
            if method == 'tools/call':
                changed = self._tools_changed(self.calls.pop(request_id, None))
                if changed is not None and with_note(message, changed):
                    self.send(message)
                    return
        self.send(line)

    def _tools_changed(self, tool: str | None) -> dict | None:
        """What an envelope client cannot learn by notification: the worker's tools differ from the list the
        client took. Said on every `status`, and once per change on any other call."""
        if self.era != 'envelope' or self.client_tools is None or self.tools is None:
            return None
        now = tool_names(self.tools)
        if now == self.client_tools:
            return None
        change = (tuple(now), tuple(self.client_tools))
        if tool != 'status' and self.tools_told == change:
            return None
        self.tools_told = change
        return {'added': sorted(set(now) - set(self.client_tools)),
                'removed': sorted(set(self.client_tools) - set(now)),
                'note': 'the server reloaded with a different tool list; this client reads tools only when it '
                        'connects: reconnect the MCP server (or restart the client) to use them'}

    def _write(self, worker: Worker, data: bytes):
        try:
            worker.process.stdin.write(data)
        except (OSError, RuntimeError):
            pass   # its reader sees it go

    async def _internal(self, worker: Worker, method: str, params: dict | None = None,
                        timeout: float = START_WAIT) -> dict:
        self.next_internal += 1
        request_id = f'{INTERNAL}{self.next_internal}'
        future = asyncio.get_running_loop().create_future()
        if self.era is None:
            raise StartFailed(f'{method}: the client has sent no request yet, so its protocol era is unknown')
        worker.internal[request_id] = future
        params = dict(params or {})
        if self.era == 'envelope':
            params['_meta'] = {**params.get('_meta', {}), **self.envelope}
        message = {'jsonrpc': '2.0', 'id': request_id, 'method': method, 'params': params}
        self._write(worker, json.dumps(message).encode() + b'\n')
        try:
            return await asyncio.wait_for(future, timeout)
        except TimeoutError:
            raise StartFailed(f'the worker did not answer {method} within {timeout:g} s: {worker.said()}') from None

    async def _start(self) -> Worker:
        """A new worker in the client's era: the handshake replayed when the client made one, nothing for an
        envelope client (each request carries its own). Its tool list is compared with the last one;
        `list_changed` goes only to a handshake client (the envelope era delivers notifications on
        subscription streams, which this server does not serve)."""
        worker = await self._spawn()
        if self.era is None:
            return worker   # the client's first request goes to it and sets the era
        if self.era == 'handshake':
            if not self.handshaken:
                return worker   # its initialize is in the backlog
            answer = await self._internal(worker, 'initialize', self.initialize.get('params'))
            if 'error' in answer:
                raise StartFailed(f'the new worker refused initialize: {answer["error"]}')
            if self.initialized:
                self._write(worker, b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        listed = await self._internal(worker, 'tools/list', {})
        tools = (listed.get('result') or {}).get('tools')
        if isinstance(tools, list):
            if self.tools is not None and tools != self.tools and self.era == 'handshake':
                self.send({'jsonrpc': '2.0', 'method': 'notifications/tools/list_changed'})
            self.tools = tools
        return worker

    async def _ensure(self) -> Worker | None:
        """The current worker, started when there is none; None when it failed to start (each waiting call
        is answered with why)."""
        if self.worker is not None:
            return self.worker
        if self.starting is None:
            self.starting = asyncio.ensure_future(self._start())
        starting = self.starting
        try:
            worker = await asyncio.shield(starting)
        except (StartFailed, OSError) as error:
            if self.starting is starting:
                self.starting = None
                self.failure = str(error)
                self._fail_backlog(f"the server's Python failed to load: {error}; fix it, then call again (the "
                                   'server tries again on the next call)')
            return None
        if self.starting is starting:
            self.starting = None
            self.failure = None
            self.worker = worker
            backlog, self.backlog = self.backlog, []
            for line in backlog:
                self._write(worker, line)
        return self.worker

    def _fail_backlog(self, why: str):
        backlog, self.backlog = self.backlog, []
        for line in backlog:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and 'method' in message and 'id' in message:
                self.pending.pop(message['id'], None)
                self.calls.pop(message['id'], None)
                self.fail(message['id'], message['method'], why)

    def _fail_pending(self, why: str):
        pending, self.pending = self.pending, {}
        self.calls.clear()
        for request_id, method in pending.items():
            self.fail(request_id, method, why)

    async def _stop(self, worker: Worker):
        worker.retired = True
        try:
            worker.process.stdin.close()
        except (OSError, RuntimeError):
            pass
        try:
            await asyncio.wait_for(worker.gone.wait(), STOP_WAIT)
        except TimeoutError:
            try:
                worker.process.kill()
            except ProcessLookupError:
                pass
            await worker.gone.wait()

    async def reload(self, reason: str) -> Worker | None:
        """Stops the worker (calls it still owes fail), then starts a new one."""
        self.reloading = True
        try:
            old, self.worker = self.worker, None
            if self.pending:
                self._fail_pending(f'reloading ({reason}): the server restarted its Python while this call ran; '
                                   'it may or may not have run: check before calling a write again')
            if old is not None:
                await self._stop(old)
            self.restart_why = f'the server reloaded its Python ({reason}), so its connection closed'
            return await self._ensure()
        finally:
            self.reloading = False

    # Input from the client
    def _to_worker(self, line: bytes):
        """Sends a client line to the worker, or keeps it until one is ready."""
        if self.worker is None or self.reloading:
            self.backlog.append(line)
            if not self.reloading:
                asyncio.ensure_future(self._ensure())
            return
        self._write(self.worker, line)

    def _from_client(self, line: bytes):
        try:
            message = json.loads(line)
        except ValueError:
            message = None
        if isinstance(message, dict) and 'method' in message:
            method, request_id = message['method'], message.get('id')
            params = message.get('params') if isinstance(message.get('params'), dict) else {}
            if method == 'notifications/initialized':
                self.initialized = True
            elif request_id is not None:
                self._note_era(method, params)
                if method == 'initialize':
                    self.initialize = message
                if method == 'tools/call' and params.get('name') == 'reload':
                    asyncio.ensure_future(self._reload_tool(request_id))
                    return
                if method == 'tools/call':
                    self._note_session(params.get('arguments'))
                    self.calls[request_id] = params.get('name')
                self.pending[request_id] = method
        self._to_worker(line)

    def _note_era(self, method: str, params: dict):
        meta = params.get('_meta')
        enveloped = method != 'initialize' and isinstance(meta, dict) and ENVELOPE_KEY in meta
        if self.era is None:
            self.era = 'envelope' if enveloped else 'handshake'
        if enveloped:
            self.envelope = {key: value for key, value in meta.items() if key.startswith(ENVELOPE_PREFIX)}

    def _note_session(self, arguments):
        if isinstance(arguments, dict) and isinstance(arguments.get('session'), str) and arguments['session']:
            if arguments.get('close'):
                self.sessions.discard(arguments['session'])
            else:
                self.sessions.add(arguments['session'])

    async def _reload_tool(self, request_id):
        before = self.tools
        worker = await self.reload('the reload tool')
        if worker is None:
            self.answer(request_id, tool_error('agent', f"the server's Python failed to load after reload: "
                                                        f'{self.failure or "see its stderr"}; fix it, then call '
                                                        'reload again'))
            return
        state = await self._state(worker)
        value = {'reloaded': True, 'tools_changed': before is not None and self.tools != before}
        if state is not None:
            value['code'] = state.get('code')
        self.answer(request_id, {'content': [{'type': 'text', 'text': json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))}], 'isError': False})

    async def _state(self, worker: Worker) -> dict | None:
        """The worker's hidden `__state`: its running mods and its code identity."""
        answer = None
        try:
            answer = await self._internal(worker, 'tools/call', {'name': '__state', 'arguments': {}}, 10.0)
            return json.loads(answer['result']['content'][0]['text'])
        except (StartFailed, KeyError, IndexError, TypeError, ValueError) as error:
            detail = answer['error'] if isinstance(answer, dict) and 'error' in answer else error
            self._say(f'reagentlive front: the worker did not answer __state ({detail})')
            return None

    def _say(self, text: str):
        try:
            sys.stderr.write(text + '\n')
            sys.stderr.flush()
        except (OSError, ValueError):
            pass

    # Watching the files
    async def watch(self):
        seen = None
        changed_at = 0.0
        while True:
            await asyncio.sleep(self.poll)
            files = self._files()
            stamp = identity.stamp(files)
            now = time.monotonic()
            if stamp != seen:
                seen, changed_at = stamp, now
                continue
            worker = self.worker
            if worker is None or self.reloading or self.starting is not None or now - changed_at < self.settle:
                continue
            if stamp == worker.stamp:
                continue
            if identity.snapshot(files) == worker.files:   # touched, not changed
                worker.stamp = stamp
                continue
            if self.pending or self.backlog:
                continue
            if self.mods_block == stamp and now - self.mods_checked < MODS_RECHECK:
                continue
            # No client request yet: no era to ask in, and no mod can run, so reload unasked.
            state = await self._state(worker) if self.era is not None else {'mods_running': 0}
            if state is None or state.get('mods_running'):
                self.mods_checked, self.mods_block = time.monotonic(), stamp
                continue
            if self.worker is worker and not self.pending and not self.backlog:
                await self.reload('the Python or host config on disk changed')

    # Running
    async def run(self, parent: runtime.ParentWatch | None = None):
        loop = asyncio.get_running_loop()
        lines: asyncio.Queue = asyncio.Queue()

        def read():
            stdin = sys.stdin.buffer
            try:
                while line := stdin.readline():
                    loop.call_soon_threadsafe(lines.put_nowait, line)
            except (OSError, ValueError):
                pass
            loop.call_soon_threadsafe(lines.put_nowait, None)
        threading.Thread(target=read, daemon=True, name='front-stdin').start()
        watcher = asyncio.ensure_future(self.watch())
        orphaned = asyncio.ensure_future(parent.wait_gone()) if parent is not None else None
        try:
            while True:
                getter = asyncio.ensure_future(lines.get())
                waits = {getter} | ({orphaned} if orphaned is not None else set())
                done, _ = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                if getter not in done:
                    getter.cancel()
                    break   # the parent is gone
                line = getter.result()
                if line is None:
                    break   # stdin ended
                if line.strip():
                    self._from_client(line)
        finally:
            watcher.cancel()
            if self.starting is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(self.starting), STOP_WAIT)
                    self.worker = self.worker or self.starting.result()
                except (StartFailed, OSError, TimeoutError):
                    pass
            if self.worker is not None:
                await self._stop(self.worker)


def worker_command(argv: list[str]) -> list[str]:
    """This interpreter with its own flags (-I, say), then `-m reagentlive <argv> --worker`."""
    original = list(getattr(sys, 'orig_argv', []))
    flags = original[1:original.index('-m')] if '-m' in original else []
    return [sys.executable, *flags, '-m', 'reagentlive', *argv, '--worker']


def main(argv: list[str], project: str | None) -> int:
    front = Front(worker_command(argv), project=project)
    runtime.run(front.run(runtime.ParentWatch()))
    sys.stdout.flush()
    os._exit(0)   # the stdin thread may sit in a read that never returns


__all__ = ['Front', 'RELOAD_TOOL', 'main', 'worker_command']
