"""The verbs every frontend serves (MCP tools, CLI commands): a chunk call,
`describe` and `status`, over one client, the result budget and the Python log.

    tools = Tools(Client(prefix, pid), CallLog(client='mcp'))
    answer = await tools.lua('lua_read', chunk='return mem.modules()[1]')
    answer.text, answer.ok

A server or CLI run holds one Tools per live agent in a pool (verbs/targets.py), which resolves each call's
`target`; a pooled Tools names its agent (`target`) in every answer's `target` key.

An engine module's verbs are functions of a Tools in its own package (engines.py), answering
through `answer` and `local_answer`. The code verbs (`code`: disasm, xrefs and the rest)
run in the code helper on image snapshots (reagentlive.code). A host's own verbs come from its `--project`
folder (verbs/project.py), each a project Lua file run like lua_read. Tick mods (`mod_start`, `mod_stop`,
`mod_list`) run in the agent; each verb is one call (verbs/mods.py).
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, replace

from .. import ida_workspace as ida_workspace_module
from .. import identity, scripts
from ..budget import DEFAULT_MAX_CHARS, DEFAULT_OPTIONS, Options, render
from ..client.client import Client, Outcome, convert_args, failed
from ..client.connection import CallFailed
from ..client.status import StatusError, tick_count_ms
from ..code import CodeTools
from ..log import CallLog
from .mods import Mods

DESCRIBE_CHUNK = 'local filter, options = ...\nreturn rl.describe(filter, options)'
MODULES_CHUNK = "return rl.describe('?').modules"   # no op name holds '?': the modules alone
STATUS_TIMEOUT = 3.0
RATE_SAMPLE = 0.25
LOCAL_MORE = 'its value is built here, never kept as `last`'   # A cut local verb's digest: no session to refine in.


@dataclass
class Answer:
    text: str
    ok: bool
    record: dict | None = None


def code_report(loaded: identity.Loaded | None, reload: str) -> dict | None:
    """Which code runs: version, hashes of the loaded Python and of the Lua library the next call sends, and
    whether the Python on disk differs (stale) with what happens about it."""
    if loaded is None:
        return None
    out = loaded.report()
    out['reload'] = reload
    if out['stale']:
        if reload == 'off':
            out['note'] = 'restart the MCP server to load the changed Python (it runs with --no-reload)'
        else:
            out['note'] = 'reloads once no call runs (or call reload)'
    front = os.environ.get('REAGENTLIVE_FRONT')
    if reload == 'auto' and front and front != identity.digest(identity.snapshot(
            [identity.PACKAGE / name for name in identity.FRONT_FILES])):
        out['front_stale'] = True
        out['front_note'] = "the server's front process changed: restart the MCP client to load it"
    return out


class Tools:
    def __init__(self, client: Client, log: CallLog | None = None, *, max_chars: int = DEFAULT_MAX_CHARS,
                 options: Options = DEFAULT_OPTIONS, helper=None, cache=None):
        """`helper` and `cache`: the code helper and snapshot cache, shared by a pool's Tools (else this one's)."""
        self.client, self.log = client, log or CallLog(path='')
        self.max_chars, self.options = max_chars, options
        self.code = CodeTools(client, self.log, max_chars=max_chars, options=options, helper=helper, cache=cache)
        self.target = None                           # the pool's targets.Agent
        self.named = False                           # name the target in every answer (the MCP server's pool)
        self.mods = Mods(client)
        self.loaded: identity.Loaded | None = None   # the Python this process loaded (status's `code`)
        self.reload = 'off'                          # 'auto' under the reloading front (mcp/front.py)
        self.names = None                            # the host's names (names.HostNames), when on

    def use_names(self, host):
        """Turns the host's names on (a names.HostNames) or off (None): the prelude every call carries (and the
        map it loads into the agent), display names in results and error messages, the SDK file's readable names
        and the code tools' labels."""
        self.names = host
        self.client.prelude = host.prelude if host is not None else None
        self.code.labels = host.labels if host is not None else []

    def code_report(self) -> dict | None:
        """Which code runs: version, hashes of the loaded Python and of the Lua library the next call sends, and
        whether the Python on disk differs (stale) with what happens about it."""
        return code_report(self.loaded, self.reload)

    @property
    def label(self) -> str | None:
        return self.target.label if self.named and self.target is not None else None

    def serve(self, agent, named: bool):
        """The pool's agent (targets.Agent) this Tools serves; `named`: every answer names it."""
        self.target, self.named = agent, named
        self.code.target = self.label

    def worker_state(self) -> Answer:
        """The front's `__state`: the code identity."""
        return self._json({'code': self.code_report()})

    def answer(self, tool: str, outcome: Outcome, *, session: str | None, kept: bool, max_chars: int | None,
                options: Options | None = None, rename: bool = False, more: str | None = None, **extra) -> Answer:
        """`more`: for a value built here (no session keeps it), how the tool's own arguments narrow it."""
        names = None
        if rename and self.names is not None and outcome.envelope.get('value') is not None:
            outcome.envelope['value'], names = self.names.rename(outcome.envelope['value'])
        error = outcome.envelope.get('error')
        if self.names is not None and isinstance(error, dict) and isinstance(error.get('message'), str):
            error['message'], _ = self.names.rename_text(error['message'])
        rendered = render(outcome.envelope, max_chars=self.max_chars if max_chars is None else max_chars,
                          session=session if kept else None, options=self.options if options is None else options,
                          notices=outcome.notices, names=names, more=more, target=self.label)
        record = self.log.record(tool, outcome, rendered, session=session, target=self._target(), **extra)
        return Answer(rendered.text, rendered.ok, record)

    def _target(self):
        return self.client.view.pid if self.client.view is not None else self.client.pid

    async def lua(self, tool: str, *, chunk: str | None = None, file=None, args=None, session: str | None = None,
                  close: bool = False, mutating: bool = False, timeout: float | None = None,
                  max_chars: int | None = None, deadline_us: int = 0, max_rows: int = 0, max_bytes: int = 0,
                  preamble: str | None = None) -> Answer:
        outcome = await self.client.run(chunk=chunk, file=file, args=convert_args(list(args or [])),
                                        session=session, close=close, preamble=preamble,
                                        mutating=mutating, timeout=timeout, deadline_us=deadline_us,
                                        max_rows=max_rows, max_bytes=max_bytes)
        return self.answer(tool, outcome, session=session or None, kept=bool(session) and not close,
                            max_chars=max_chars, rename=True)

    async def host_verb(self, verb, paths: list[str], arguments: dict, *, session: str | None = None,
                        timeout: float | None = None, max_chars: int | None = None,
                        deadline_us: int | None = None) -> Answer:
        """A project's verb (verbs/project.py HostVerb): its files with its mapped args, logged under its name,
        under the verb's deadline unless the call gives one."""
        args = verb.args(arguments) if verb.args else []
        outcome = await self.client.run(file=list(paths), args=convert_args(list(args)), session=session,
                                        mutating=verb.mutating, timeout=timeout,
                                        deadline_us=deadline_us or verb.deadline_us)
        return self.answer(verb.name, outcome, session=session or None, kept=bool(session), max_chars=max_chars,
                            rename=True)

    async def code_verb(self, verb: str, args: dict | None = None, *, live=None, timeout: float | None = None,
                        max_chars: int | None = None):
        """One code verb (by its code-helper name: disasm, xrefs, touches, disp-scan, vcalls, sig-check, sig-bytes,
        labels-sign, labels-port, labels-check) with its args, on the helper; `live` ranges are read from the target."""
        return await self.code.call(verb, args, live=live, timeout=timeout, max_chars=max_chars)

    async def ida_workspace(self, *, mode: str = 'shared', seed: bool | None = None, addr=None,
                            save: str | None = None, module: str | None = None,
                            max_chars: int | None = None) -> Answer:
        """The IDA database to open for the target's build (ida_workspace.py): the build's shared one, made and
        pre-seeded on first use, or a fresh private one."""
        started = time.monotonic()
        notices: list[str] = []
        try:
            value = await ida_workspace_module.prepare(self, mode=mode, seed=seed, addr=addr, save=save,
                                                       module=module)
            notices = value.pop('notices', [])
            envelope = {'ok': True, 'value': value}
        except ValueError as error:
            envelope = failed(0, 'runtime', f'ida_workspace: {error}')
        except OSError as error:
            envelope = failed(0, 'file', f'ida_workspace: {error}')
        return self.local_answer('ida_workspace', envelope, started, max_chars=max_chars, notices=notices)

    def local_answer(self, tool: str, envelope: dict, started: float, *, max_chars: int | None,
                     notices: list[str] | None = None) -> Answer:
        """A verb that ran here, not as one chunk (exports, ida_workspace): its envelope, timed from `started`
        (time.monotonic), rendered with no address keys: its values are paths, counts and RVAs as written."""
        outcome = Outcome(envelope, 0, self.client.connection.generation if self.client.connection else None,
                          duration_ms=round((time.monotonic() - started) * 1000, 1), notices=notices or [])
        plain = replace(self.options, address_keys=frozenset(), address_suffixes=(),
                        address_list_keys=frozenset())
        return self.answer(tool, outcome, session=None, kept=False, max_chars=max_chars, options=plain,
                           more=LOCAL_MORE)

    async def close(self):
        """Ends the code helper, if one started (tick mods run in the agent and go on)."""
        await self.code.close()

    def _json(self, value, ok: bool = True) -> Answer:
        return Answer(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=repr), ok)

    def refused(self, tool: str, error: CallFailed) -> Answer:
        return self.answer(tool, Outcome(failed(0, error.kind, error.message), 0, None), session=None, kept=False,
                            max_chars=None)

    async def _mod(self, tool: str, call) -> Answer:
        try:
            outcome = await call
        except CallFailed as error:
            return self.refused(tool, error)
        return self.answer(tool, outcome, session=None, kept=False, max_chars=None)

    async def mod_start(self, name: str, *, chunk: str | None = None, file=None, replace: bool = False) -> Answer:
        """Starts a tick mod in the agent (verbs/mods.py): its row once it left `starting`, or the error that
        turned it off."""
        return await self._mod('mod_start', self.mods.start(name, chunk=chunk, file=file, replace=replace))

    async def mod_stop(self, name: str) -> Answer:
        """Stops a tick mod (any client's; '*' every one): its row once on_stop ended."""
        return await self._mod('mod_stop', self.mods.stop(name))

    async def mod_list(self, name: str | None = None) -> Answer:
        """Every tick mod the agent runs or turned off, whoever started it: one call, not writing."""
        return await self._mod('mod_list', self.mods.list(name))

    async def describe(self, filter: str | None = None, *, examples: bool = False, session: str | None = None,
                       timeout: float | None = None, max_chars: int | None = None) -> Answer:
        """Ops (and modules) matching `filter`, the library functions whose name holds it (from their files'
        headers) and the scripts whose path or purpose holds it (`reagentlive.scripts`); with a session, that
        session's globals too."""
        options = {'examples': bool(examples), 'globals': bool(session)}
        outcome = await self.client.run(chunk=DESCRIBE_CHUNK, args=[filter or '', options], session=session,
                                        keep_last=True, timeout=timeout)
        value = outcome.envelope.get('value') if outcome.ok else None
        if isinstance(value, dict):
            functions = scripts.library(filter or '')
            if functions:
                value['library'] = functions
            found = scripts.index(filter or '')
            if found:
                value['scripts'] = found
        return self.answer('describe', outcome, session=session or None, kept=False, max_chars=max_chars)

    def _board_report(self, view) -> dict:
        """Every named session on the agent's board (any client's), with `mine` for this client's, and the
        connection count; or why there is no board."""
        try:
            board = view.board()
            header = board.header() if board is not None else None
        except StatusError as error:
            return {'board': str(error)}
        if board is None:
            return {'board': view.board_error or 'none'}   # another layout's says which to update
        if header is None:
            return {'board': 'none written yet'}
        sessions = []
        for row in board.rows():
            entry = row.to_dict()
            entry['mine'] = row.name in self.client.sessions
            if not entry['note']:
                del entry['note']
            sessions.append(entry)
        out = {'connections': header.connections, 'sessions': sessions}
        if header.sessions > len(sessions):
            out['sessions_not_shown'] = header.sessions - len(sessions)
        return out

    async def status(self) -> Answer:
        """The agent's state from its status section, the modules from a short call, and every named session from
        its board."""
        try:
            view = self.client._status()
            header = view.header()
        except (CallFailed, StatusError) as error:
            text = error.message if isinstance(error, CallFailed) else str(error)
            outcome = Outcome(failed(0, 'agent', text), 0, None)
            answer = self.answer('status', outcome, session=None, kept=False, max_chars=0)
            code = self.code_report()
            if code is not None:
                document = json.loads(answer.text)
                document['code'] = code
                answer.text = json.dumps(document, ensure_ascii=False, separators=(',', ':'))
            return answer
        first, started = view.tick(), time.monotonic()
        report = {'pid': view.pid, 'section': view.name}
        if header is None:
            report['agent'] = 'none live (starting, or a takeover is writing the section)'
        else:
            report.update(build=header.build, generation=header.generation, agent_id=header.agent_id,
                          protocol_major=header.protocol_major, registry_hash=f'0x{header.registry_hash:016x}',
                          endpoint=header.endpoint)
            if header.forced:
                report['forced'] = 'started without the old agent stopping: a module may report a conflict'
        modules = None
        if header is not None:
            outcome = await self.client.run(chunk=MODULES_CHUNK, timeout=STATUS_TIMEOUT)
            modules = outcome.envelope.get('value') if outcome.ok else {
                'error': (outcome.envelope.get('error') or {}).get('message')}
        wait = RATE_SAMPLE - (time.monotonic() - started)
        if wait > 0:
            await asyncio.sleep(wait)
        ticks, now_ms = view.ticks(), tick_count_ms()
        report.update(
            tick=ticks.tick, last_tick=ticks.kind,
            last_tick_age_ms=now_ms - ticks.last_tick_ms if ticks.last_tick_ms else None,
            last_engine_tick_age_ms=now_ms - ticks.last_engine_tick_ms if ticks.last_engine_tick_ms else None,
            ticks_per_second=round((ticks.tick - first) / max(time.monotonic() - started, 1e-3), 1))
        if ticks.stop_request:
            report['stop_request'] = ticks.stop_request
        if modules is not None:
            report['modules'] = modules
        connection = self.client.connection
        report['connected'] = bool(connection and connection.alive)
        report.update(self._board_report(view))
        report['code'] = self.code_report()
        if self.names is not None:
            report['names'] = self.names.status()
        report = {key: value for key, value in report.items() if value is not None}
        text = json.dumps(report, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=repr)
        if self.label is not None:   # named first, as every answer's head
            text = '{"target":' + json.dumps(self.label, ensure_ascii=False) + ',' + text[1:]
        return Answer(text, True)
