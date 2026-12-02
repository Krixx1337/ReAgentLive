"""python -m reagentlive: the CLI and the MCP server's entry point.

    python -m reagentlive run <file.lua | -e chunk> [args...]   one call; args are hex, numbers, JSON or text
    python -m reagentlive describe [filter] [--examples]
    python -m reagentlive game-thread [state|find|arm|off] [--force] [--wait-ms N]
    python -m reagentlive status
    python -m reagentlive <code verb> [key=value...] [--live A:N]   disasm, xrefs, touches, disp-scan, vcalls,
                                                     sig-check, sig-bytes, labels-sign, labels-port, labels-check
    python -m reagentlive export-labels --file PATH [--module NAME] [--kinds exec,vtable]
    python -m reagentlive export-layout --file PATH [--closure N] TYPE...
    python -m reagentlive sdk-dump [--timeout S] [--no-functions] [--file F]   every loaded type into <home>/sdk/<build key>.jsonl (merged), or F (fresh)
    python -m reagentlive assets-export [--match T] [--max N] CLASS...   live objects to <home>/assets/<build key>/
    python -m reagentlive ida-workspace [--fresh] [--seed] [--addr A] [--save F] [--module M]   the IDA database to open
    python -m reagentlive verb <name> [key=value...]       a --project host verb (verbs/project.py)
    python -m reagentlive mod run <file.lua>... [--name N]...   tick mods in the foreground until Ctrl+C (mod_run.py)
    python -m reagentlive mcp [--read-only]
    python -m reagentlive capture [--out DIR] [--sample N]   the ue tests' fixture from a live engine

Every command takes --pid (else the one process with a live agent) and
--prefix (the host's status-section prefix), and --project (a host's verbs and scripts folder). A CLI run is its own connection,
so it names no session: nothing outlives it. A code verb takes the verb's args as
key=value (save.file=x.jsonl nests; values are hex, numbers, JSON or text, as
run's args) and runs in the code helper on the cache's snapshots. Every command prints one JSON
document, as the MCP tools answer (a usage error too: {"error": {"kind": "usage", ...}}); `mod run` prints
one JSON object per line while it runs. Exit codes: 0 answered, 1 the call failed, 2 a usage error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from ..budget import DEFAULT_MAX_CHARS
from ..budget.result import refusal
from ..client.client import DROPPED, DEFAULT_PREFIX, DEFAULT_STALL, DEFAULT_TIMEOUT, Client, convert_args
from ..code import VERBS as CODE_VERBS
from .. import identity, runtime
from ..log import CallLog
from ..runtime import ParentWatch
from ..verbs import Tools
from . import mod_run


def parse_arg(text: str):
    """A command-line arg: hex as MCP args take it ("0x10", "-0x10"; "'0x10" the literal text), then JSON
    (numbers, true, null, lists, maps, a quoted string), else text."""
    converted = convert_args(text)
    if converted != text:
        return converted
    try:
        return json.loads(text)
    except ValueError:
        return text


def code_args(pairs: list[str]) -> dict:
    """key=value pairs as a code verb's args; a dotted key nests (view.limit=5 is {"view": {"limit": 5}})."""
    out: dict = {}
    for pair in pairs:
        key, sep, text = pair.partition('=')
        if not sep or not key:
            raise ValueError(f'{pair!r}: an arg is key=value')
        holder = out
        *outer, last = key.split('.')
        for part in outer:
            holder = holder.setdefault(part, {})
            if not isinstance(holder, dict):
                raise ValueError(f'{key}: {part} is not a map')
        holder[last] = parse_arg(text)
    return out


def live_range(text: str) -> list:
    address, sep, length = text.partition(':')
    if not sep:
        raise argparse.ArgumentTypeError(f'{text!r}: a range is ADDRESS:LENGTH')
    return [int(address, 0), int(length, 0)]


class Parser(argparse.ArgumentParser):
    """argparse whose errors are the usage document every result is, not text on stderr."""

    def error(self, message):
        print(refusal('usage', f'{self.prog}: {message}'))
        raise SystemExit(2)


def parser() -> argparse.ArgumentParser:
    common = Parser(add_help=False)
    common.add_argument('--pid', type=int, help='the target process (default: the one with a live agent)')
    common.add_argument('--prefix', default=DEFAULT_PREFIX, help=f'the status-section prefix (default {DEFAULT_PREFIX})')
    common.add_argument('--stall', type=float, default=DEFAULT_STALL,
                        help=f'seconds without a tick before a waiting call fails (default {DEFAULT_STALL:g})')
    common.add_argument('--project', default=None, help="a host's folder: its verbs.py and lua/ scripts")
    common.add_argument('--log', default=None, help='the JSONL call log (default REAGENTLIVE_LOG, else logs under REAGENTLIVE_HOME or ~/.reagentlive; "" none)')
    top = Parser(prog='python -m reagentlive', description=__doc__.split('\n\n')[0])
    commands = top.add_subparsers(dest='command', required=True)
    run = commands.add_parser('run', parents=[common], help='run one chunk or file')
    run.add_argument('-e', dest='chunk', help='a chunk to run (after the file, if one is given too)')
    run.add_argument('--file', action='append', default=[], help='another file to run first (repeatable)')
    run.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT, help=f'seconds (default {DEFAULT_TIMEOUT:g})')
    run.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    run.add_argument('--deadline-us', type=int, default=0)
    run.add_argument('--max-rows', type=int, default=0)
    run.add_argument('--max-bytes', type=int, default=0)
    run.add_argument('--write', action='store_true', help='set the mutating bit (writes and engine calls run)')
    run.add_argument('rest', nargs='*', help='<file.lua> unless -e is given, then args')
    describe = commands.add_parser('describe', parents=[common], help='list the ops')
    describe.add_argument('filter', nargs='?', default=None)
    describe.add_argument('--examples', action='store_true')
    describe.add_argument('--max-chars', type=int, default=0)
    gt = commands.add_parser('game-thread', parents=[common],
                             help='inspect, check, arm or disarm the Unreal game-thread Draw hook')
    gt.add_argument('action', nargs='?', choices=('state', 'find', 'arm', 'off'), default='state')
    gt.add_argument('--force', action='store_true', help='override a failed entry check on arm')
    gt.add_argument('--wait-ms', type=int, default=2000, help='ms to wait for find/arm (default 2000)')
    gt.add_argument('--timeout', type=float, default=None)
    commands.add_parser('status', parents=[common], help="the agent's state")
    capture = commands.add_parser('capture', parents=[common],
                                  help="save the ue tests' captured image (needs ue ready, on an engine tick)")
    capture.add_argument('--out', default=None, help='the root folder (default REAGENTLIVE_HOME, else %%USERPROFILE%%\\.reagentlive)')
    capture.add_argument('--sample', type=int, default=2000, help='objects sampled across the table (default 2000)')
    for verb in CODE_VERBS:
        code = commands.add_parser(verb, parents=[common], help=f'{verb} in the code helper')
        code.add_argument('pairs', nargs='*', metavar='key=value', help="the verb's args")
        code.add_argument('--live', action='append', type=live_range, default=[], metavar='A:N',
                          help='read A..A+N from the target, not the snapshot (repeatable)')
        code.add_argument('--timeout', type=float, default=None, help="seconds for the helper's answer")
        code.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    exp_labels = commands.add_parser('export-labels', parents=[common],
                                     help='export reflected exec/vtable labels into a labels JSONL file')
    exp_labels.add_argument('--file', required=True, help='destination labels JSONL file (merged in place)')
    exp_labels.add_argument('--module', default=None, help='module name or base (default: main module)')
    exp_labels.add_argument('--kinds', default='exec,vtable', help='comma-separated kinds: exec,vtable')
    exp_labels.add_argument('--timeout', type=float, default=None, help='seconds per export call (default 300)')
    exp_labels.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    exp_layout = commands.add_parser('export-layout', parents=[common],
                                     help='export reflected classes, structs, fields and enums into a layout JSONL file')
    exp_layout.add_argument('--file', required=True, help='destination layout JSONL file')
    exp_layout.add_argument('--closure', type=int, default=None, help='follow super chains and field references N steps')
    exp_layout.add_argument('--timeout', type=float, default=None, help='seconds per export batch (default 180)')
    exp_layout.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    exp_layout.add_argument('types', nargs='+', help='class, struct or enum names to export')
    sdk = commands.add_parser('sdk-dump', parents=[common],
                              help="walk every loaded class, struct and enum into this build's SDK file (merged)")
    sdk.add_argument('--timeout', type=float, default=None, help='seconds per page of the walk (default 120)')
    sdk.add_argument('--no-functions', dest='functions', action='store_false',
                     help="leave out each class's functions (kept from an earlier dump)")
    sdk.add_argument('--file', default=None, help="write a fresh, unmerged file here instead of the build's SDK file")
    sdk.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    assets = commands.add_parser('assets-export', parents=[common],
                                 help="each live object of the classes to its own JSON file (this build's folder)")
    assets.add_argument('--match', default=None, help='only objects whose name holds this text (any case)')
    assets.add_argument('--max', type=int, default=None, help='objects written at most (default and cap 2000)')
    assets.add_argument('--timeout', type=float, default=None, help='seconds per call (default 120)')
    assets.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    assets.add_argument('classes', nargs='+', help='class names (subclasses count)')
    ida = commands.add_parser('ida-workspace', parents=[common],
                              help="the IDA database to open for this build (shared, or --fresh)")
    ida.add_argument('--fresh', action='store_true', help='a private, cold database that contributes nothing back')
    ida.add_argument('--seed', action='store_true', help='with --fresh: fetch and name the labelled functions')
    ida.add_argument('--addr', default=None, help='a function start to add first')
    ida.add_argument('--save', default=None, help='a save file of the build (for no target)')
    ida.add_argument('--module', default=None, help='module name (default: main module)')
    ida.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    verb = commands.add_parser('verb', parents=[common], help="a --project host verb")
    verb.add_argument('name')
    verb.add_argument('pairs', nargs='*', metavar='key=value', help="the verb's args (as run's: hex, numbers, JSON or text)")
    verb.add_argument('--timeout', type=float, default=None)
    verb.add_argument('--deadline-us', type=int, default=None, help="the most one tick holds (default: the verb's)")
    verb.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    mod = commands.add_parser('mod', help='tick mods from a terminal')
    mod_commands = mod.add_subparsers(dest='mod_command', required=True)
    run_mod = mod_commands.add_parser('run', parents=[common],
                                      help='run tick mods until Ctrl+C, then stop them (on_stop runs)')
    run_mod.add_argument('files', nargs='+', metavar='file.lua', help='one mod per file')
    run_mod.add_argument('--name', action='append', default=[],
                         help="a mod's name, once per file in order (default: each file's stem)")
    mcp = commands.add_parser('mcp', parents=[common], help='serve the MCP tools on stdio')
    mcp.add_argument('--read-only', action='store_true', help='serve no lua_write')
    mcp.add_argument('--name', default='reagentlive', help='the server name clients show')
    mcp.add_argument('--no-reload', action='store_true',
                     help='serve in one process: a change to the Python needs a server restart (default: a front '
                          'process restarts the tools when their Python changes, or on the reload tool)')
    mcp.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)   # started by the front
    return top


def usage(message: str):
    """A usage error as the one JSON document every result is (exit 2)."""
    print(refusal('usage', message))


def load_project(args):
    """The --project folder, or None; exits 2 on a broken one (its verbs are checked at start)."""
    if not args.project:
        return None
    from ..mcp.server import tool_list
    from ..verbs.project import ProjectError, load
    try:
        return load(args.project, frozenset(tool.name for tool in tool_list(False, native=True)) | {'reload', '__state'})
    except ProjectError as error:
        usage(str(error))
        raise SystemExit(2)


async def command(args) -> int:
    async with Client(args.prefix, args.pid, stall=args.stall) as client:
        tools = Tools(client, CallLog(args.log, client='cli'))
        project = getattr(args, 'loaded_project', None)
        tools.use_names(project.names if project else None)
        try:
            return await _command(args, tools, client)
        finally:
            await tools.close()


async def _command(args, tools, client) -> int:
    if args.command == 'verb':
        project = args.loaded_project
        verb = project.verbs.get(args.name) if project else None
        if verb is None:
            known = ', '.join(project.verbs) if project and project.verbs else 'none (give --project)'
            usage(f'no host verb {args.name!r}; verbs: {known}')
            return 2
        try:
            verb_args = code_args(args.pairs)
        except ValueError as error:
            usage(str(error))
            return 2
        answer = await tools.host_verb(verb, project.path(verb), verb_args, timeout=args.timeout,
                                       max_chars=args.max_chars, deadline_us=args.deadline_us)
    elif args.command in CODE_VERBS:
        try:
            verb_args = code_args(args.pairs)
        except ValueError as error:
            usage(str(error))
            return 2
        answer = await tools.code_verb(args.command, verb_args, live=args.live, timeout=args.timeout,
                                       max_chars=args.max_chars)
    elif args.command == 'export-labels':
        answer = await tools.export_labels(args.file, module=args.module, kinds=args.kinds,
                                           timeout=args.timeout, max_chars=args.max_chars)
    elif args.command == 'export-layout':
        answer = await tools.export_layout(args.file, args.types, closure=args.closure,
                                           timeout=args.timeout, max_chars=args.max_chars)
    elif args.command == 'mod':
        return await mod_run.run(tools, args.mods)
    elif args.command == 'sdk-dump':
        answer = await tools.sdk_dump(timeout=args.timeout, functions=args.functions, file=args.file,
                                     max_chars=args.max_chars)
    elif args.command == 'ida-workspace':
        answer = await tools.ida_workspace(mode='fresh' if args.fresh else 'shared',
                                           seed=args.seed if args.fresh else None, addr=args.addr, save=args.save,
                                           module=args.module, max_chars=args.max_chars)
    elif args.command == 'assets-export':
        answer = await tools.assets_export(args.classes, match=args.match, max=args.max, timeout=args.timeout,
                                           max_chars=args.max_chars)
    elif args.command == 'run':
        rest = list(args.rest)
        files = list(args.file)
        if args.chunk is None:
            if not rest:
                usage('run needs <file.lua> or -e <chunk>')
                return 2
            files.append(rest.pop(0))
        answer = await tools.lua('cli_run', chunk=args.chunk, file=files or None,
                                 args=[parse_arg(text) for text in rest], mutating=args.write,
                                 timeout=args.timeout, max_chars=args.max_chars, deadline_us=args.deadline_us,
                                 max_rows=args.max_rows, max_bytes=args.max_bytes)
    elif args.command == 'describe':
        answer = await tools.describe(args.filter, examples=args.examples, max_chars=args.max_chars)
    elif args.command == 'game-thread':
        answer = await tools.game_thread(args.action, force=args.force, wait_ms=args.wait_ms, timeout=args.timeout)
    elif args.command == 'capture':
        from ..client.capture import CopyFailed, capture_fixture
        try:
            summary = await capture_fixture(client, args.out, sample=args.sample)
        except CopyFailed as error:
            print(refusal('fault', f'capture failed: {error}'))
            return 1
        print(json.dumps(summary))
        return 0
    else:
        answer = await tools.status()
    print(answer.text)
    return 0 if answer.ok else 1


def utf8_output():
    """Prints UTF-8 to a pipe or file whatever the console's code page: target text (names, chat) holds
    characters a code page like cp1252 cannot, which would raise UnicodeEncodeError mid-print. A real
    console already takes UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, 'reconfigure') and \
                (stream.encoding or '').replace('-', '').lower() != 'utf8':
            stream.reconfigure(encoding='utf-8', errors='backslashreplace')


def lost_sessions(client: Client):
    """A worker the front restarted: the sessions its client named before (REAGENTLIVE_LOST_SESSIONS), so the
    first call naming one says it is new and why."""
    try:
        lost = json.loads(os.environ.get('REAGENTLIVE_LOST_SESSIONS') or '{}')
        client.lost_sessions.update(dict.fromkeys(lost.get('sessions') or [], str(lost.get('why') or DROPPED)))
    except (ValueError, AttributeError, TypeError):
        pass


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    args = parser().parse_args(argv)
    if args.command == 'mcp':
        project = load_project(args)
        if not args.worker and not args.no_reload:
            from ..mcp import front
            return front.main(argv, args.project)
        import functools

        import anyio

        from ..mcp import build, serve
        client = Client(args.prefix, args.pid, stall=args.stall)
        if args.worker:
            lost_sessions(client)
        tools = Tools(client, CallLog(args.log, client='mcp'))
        tools.loaded, tools.reload = identity.Loaded(args.project), 'auto' if args.worker else 'off'
        tools.use_names(project.names if project else None)
        server = build(tools, read_only=args.read_only, name=args.name, project=project, worker=args.worker)
        anyio.run(functools.partial(serve, server, tools, ParentWatch(), worker=args.worker),
                  backend_options={'loop_factory': runtime.Loop})
        return 0
    utf8_output()
    if args.command == 'mod':
        try:
            args.mods = mod_run.plan(args.files, args.name)
        except ValueError as error:
            usage(str(error))
            return 2
    args.loaded_project = load_project(args)  # its lua/ joins the scripts describe lists
    return runtime.run(command(args))
