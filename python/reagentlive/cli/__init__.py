"""python -m reagentlive: the CLI and the MCP server's entry point.

    python -m reagentlive run <file.lua | -e chunk> [args...]   one call; args are hex, numbers, JSON or text;
                                                     -e with --file F: the chunk runs first, then F (its result)
    python -m reagentlive tool <name> [key=value...] [--json OBJ]   any MCP tool by name (tool --list: all)
    python -m reagentlive describe [filter] [--examples]
    python -m reagentlive status
    python -m reagentlive console [--prefix P] [--pid N] [--details] [--json] [--verbose] [--close-with-game]
                                                     watch every agent read-only (console.py)
    python -m reagentlive <code verb> [key=value...] [--live A:N]   disasm, xrefs, touches, disp-scan, vcalls,
                                                     sig-check, sig-bytes, labels-sign, labels-port, labels-check
    python -m reagentlive ida-workspace [--fresh] [--seed] [--addr A] [--save F] [--module M]   the IDA database to open
    python -m reagentlive verb <name> [key=value...]       a --project host verb (verbs/project.py)
    python -m reagentlive mod start <file.lua>... [--name N] [--replace]   a tick mod the agent runs until stopped
    python -m reagentlive mod stop <name | --all>          any client's mod (on_stop runs)
    python -m reagentlive mod list [name]                  every mod in the agent
    python -m reagentlive mcp [--read-only]
    python -m reagentlive <engine command> ...             each engine module's own (engines.py)

Every command takes --target (the agent: its exe name without .exe, its pid or prefix:pid; may be left
out with one agent live; verbs/targets.py), --prefix and --pid (filters: only agents under that prefix or in
that process count), and --project (a host's verbs and scripts folder). A CLI run is its own connection,
so it names no session: nothing outlives it. A code verb takes the verb's args as
key=value (save.file=x.jsonl nests; values are hex, numbers, JSON or text, as
run's args) and runs in the code helper on the cache's snapshots. Every command prints one JSON
document, as the MCP tools answer (a usage error too: {"error": {"kind": "usage", ...}}). Exit codes: 0
answered, 1 the call failed, 2 a usage error. A tick mod is the agent's: `mod start` answers once it runs
(or waits, or went off) and the mod goes on after this process ends.

`tool` reaches every tool the MCP server lists through the server's own dispatch (mcp/server.py Dispatch),
so there is no CLI subcommand per tool. Its args are key=value (a dotted key nests; a value is JSON when it
parses and the tool's schema takes more than text, else text) and/or --json (one object; pairs add to it).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from ..budget import DEFAULT_MAX_CHARS
from ..budget.result import refusal
from ..client.client import DROPPED, DEFAULT_STALL, DEFAULT_TIMEOUT, Client, convert_args
from ..client.snapshot import SnapshotCache
from ..code import VERBS as CODE_VERBS
from ..code.helper import Helper
from .. import engines, identity, runtime
from ..log import CallLog
from ..runtime import ParentWatch
from ..verbs import Tools
from ..verbs.targets import Pool, TargetError
from . import console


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
    common.add_argument('--target', default=None,
                        help='the agent: exe name without .exe, pid or prefix:pid (default: the one live agent)')
    common.add_argument('--pid', type=int, help='only agents in this process count')
    common.add_argument('--prefix', default=None, help='only agents under this status-section prefix count')
    common.add_argument('--stall', type=float, default=DEFAULT_STALL,
                        help=f'seconds without a tick before a waiting call fails (default {DEFAULT_STALL:g})')
    common.add_argument('--project', default=None, help="a host's folder: its verbs.py and lua/ scripts")
    common.add_argument('--log', default=None, help='the JSONL call log (default REAGENTLIVE_LOG, else logs under REAGENTLIVE_HOME or ~/.reagentlive; "" none)')
    top = Parser(prog='python -m reagentlive', description=__doc__.split('\n\n')[0])
    commands = top.add_subparsers(dest='command', required=True)
    pending = sorted(engines.commands(), key=lambda command: command.rank)

    def engine_commands(before: int):
        """The engines' commands ranked before a core command of rank `before` (engines.py)."""
        while pending and pending[0].rank < before:
            pending.pop(0).add(commands, common)
    run = commands.add_parser('run', parents=[common], help='run one chunk or file')
    run.add_argument('-e', dest='chunk', help='a chunk to run (before the --file files, when given: a preamble)')
    run.add_argument('--file', action='append', default=[], help='a file to run, in order (repeatable)')
    run.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT, help=f'seconds (default {DEFAULT_TIMEOUT:g})')
    run.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    run.add_argument('--deadline-us', type=int, default=0)
    run.add_argument('--max-rows', type=int, default=0)
    run.add_argument('--max-bytes', type=int, default=0)
    run.add_argument('--write', action='store_true', help='set the mutating bit (writes and engine calls run)')
    run.add_argument('rest', nargs='*', help='<file.lua> unless -e is given, then args')
    engine_commands(10)
    describe = commands.add_parser('describe', parents=[common], help='list the ops')
    describe.add_argument('filter', nargs='?', default=None)
    describe.add_argument('--examples', action='store_true')
    describe.add_argument('--max-chars', type=int, default=0)
    engine_commands(30)
    commands.add_parser('status', parents=[common], help="the agent's state")
    watch = commands.add_parser('console', help='watch every running agent, read-only, until Ctrl+C')
    watch.add_argument('--prefix', default=None, help='only agents under this prefix (default: every prefix)')
    watch.add_argument('--pid', type=int, default=None, help='only the agent in this process')
    watch.add_argument('--details', action='store_true',
                       help='the developer view: raw states, costs, strikes and events (default: the player view)')
    watch.add_argument('--json', action='store_true', help='one JSON object per line instead of the screen')
    watch.add_argument('--verbose', action='store_true',
                       help='--details plus owner, calls, ticks, endpoint and generation')
    watch.add_argument('--close-with-game', action='store_true',
                       help='with --prefix and --pid: close when that process exits cleanly (a host opens it so)')
    engine_commands(50)
    for verb in CODE_VERBS:
        code = commands.add_parser(verb, parents=[common], help=f'{verb} in the code helper')
        code.add_argument('pairs', nargs='*', metavar='key=value', help="the verb's args")
        code.add_argument('--live', action='append', type=live_range, default=[], metavar='A:N',
                          help='read A..A+N from the target, not the snapshot (repeatable)')
        code.add_argument('--timeout', type=float, default=None, help="seconds for the helper's answer")
        code.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    tool = commands.add_parser('tool', parents=[common], help='call any MCP tool by name')
    tool.add_argument('name', nargs='?', help='the tool (tool --list names them)')
    tool.add_argument('pairs', nargs='*', metavar='key=value', help="the tool's args")
    tool.add_argument('--json', dest='arguments', default=None, help='the args as one JSON object')
    tool.add_argument('--list', action='store_true', help='every tool: name, description and input schema')
    tool.add_argument('--write', action='store_true',
                      help='allow the writing tools (lua_write, mod_start, writing verbs); without it, read-only as run')
    engine_commands(70)
    ida = commands.add_parser('ida-workspace', parents=[common],
                              help="the IDA database to open for this build (shared, or --fresh)")
    ida.add_argument('--fresh', action='store_true', help='a private, cold database that contributes nothing back')
    ida.add_argument('--seed', action='store_true', help='with --fresh: fetch and name the labelled functions')
    ida.add_argument('--addr', default=None, help='a function start to add first')
    ida.add_argument('--save', default=None, help='a save file of the build (for no target)')
    ida.add_argument('--module', default=None, help='module name (default: main module)')
    ida.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    engine_commands(80)
    verb = commands.add_parser('verb', parents=[common], help="a --project host verb")
    verb.add_argument('name')
    verb.add_argument('pairs', nargs='*', metavar='key=value', help="the verb's args (as run's: hex, numbers, JSON or text)")
    verb.add_argument('--timeout', type=float, default=None)
    verb.add_argument('--deadline-us', type=int, default=None, help="the most one tick holds (default: the verb's)")
    verb.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    engine_commands(85)
    mod = commands.add_parser('mod', help='tick mods from a terminal')
    mod_commands = mod.add_subparsers(dest='mod_command', required=True)
    start_mod = mod_commands.add_parser('start', parents=[common],
                                        help='start a tick mod the agent runs until a mod stop (it writes)')
    start_mod.add_argument('files', nargs='+', metavar='file.lua', help="the mod's files, loaded in order")
    start_mod.add_argument('--name', default=None, help="the mod's name (default: the last file's stem)")
    start_mod.add_argument('--replace', action='store_true', help='stop a mod running under the name first')
    stop_mod = mod_commands.add_parser('stop', parents=[common], help="stop any client's tick mod (on_stop runs)")
    stop_mod.add_argument('name', nargs='?', default=None)
    stop_mod.add_argument('--all', action='store_true', help='every mod')
    list_mod = mod_commands.add_parser('list', parents=[common], help='every tick mod in the agent')
    list_mod.add_argument('name', nargs='?', default=None)
    engine_commands(90)
    mcp = commands.add_parser('mcp', parents=[common], help='serve the MCP tools on stdio')
    mcp.add_argument('--read-only', action='store_true', help='serve no lua_write')
    mcp.add_argument('--name', default='reagentlive', help='the server name clients show')
    mcp.add_argument('--no-reload', action='store_true',
                     help='serve in one process: a change to the Python needs a server restart (default: a front '
                          'process restarts the tools when their Python changes, or on the reload tool)')
    mcp.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)   # started by the front
    engine_commands(1 << 31)
    return top


def tool_args(pairs: list[str], arguments: str | None, schema: dict) -> dict:
    """A tool's arguments from --json and key=value pairs (ValueError when malformed). A value is text when the
    schema takes only text for its key, else JSON when it parses, else text."""
    out: dict = {}
    if arguments is not None:
        try:
            out = json.loads(arguments)
        except ValueError as error:
            raise ValueError(f'--json: not JSON ({error})') from None
        if not isinstance(out, dict):
            raise ValueError('--json: give one JSON object of the arguments')
    properties = schema.get('properties', {})
    for pair in pairs:
        key, sep, text = pair.partition('=')
        if not sep or not key:
            raise ValueError(f'{pair!r}: an arg is key=value')
        *outer, last = key.split('.')
        spec = properties.get(outer[0] if outer else last, {})
        kinds = [option.get('type') for option in spec['anyOf']] if 'anyOf' in spec else [spec.get('type')]
        value = text
        if outer or kinds != ['string']:
            try:
                value = json.loads(text)
            except ValueError:
                value = text
        holder = out
        for part in outer:
            holder = holder.setdefault(part, {})
            if not isinstance(holder, dict):
                raise ValueError(f'{key}: {part} is not a map')
        holder[last] = value
    return out


async def call_tool(args, pool):
    """`tool`: one MCP tool through the server's dispatch, or the list of them; an int is an exit code.
    Read-only, as `run`, unless --write: a writing tool is refused without it. --target stands for the
    tool's target when its args name none."""
    from ..mcp.server import Dispatch
    every = Dispatch(pool, project=args.loaded_project)
    dispatch = every if args.write else Dispatch(pool, read_only=True, project=args.loaded_project)
    if args.list:
        print(json.dumps({'tools': [{'name': tool.name, 'description': tool.description,
                                     'input_schema': tool.input_schema,
                                     'read_only': bool(tool.annotations and tool.annotations.read_only_hint)}
                                    for tool in every.listed]},
                         ensure_ascii=False, separators=(',', ':')))
        return 0
    if not args.name:
        usage('tool needs a tool name (tool --list names them)')
        return 2
    schema = dispatch.schemas.get(args.name)
    if schema is None and args.name in every.schemas:
        return Dispatch.refused(f'tool {args.name} writes the target: add --write (as run does)')
    if schema is None:
        usage(f'no tool {args.name!r}; tool --list names them')
        return 2
    try:
        arguments = tool_args(args.pairs, args.arguments, schema)
    except ValueError as error:
        usage(f'tool {args.name}: {error}')
        return 2
    if args.target is not None and 'target' in schema['properties']:
        arguments.setdefault('target', args.target)
    return await dispatch.call(args.name, arguments)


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


def tools_maker(args, log: CallLog):
    """make(prefix, pid) for a Pool: a Tools per agent, every one sharing one code helper and snapshot cache."""
    helper, cache = Helper(), SnapshotCache()

    def make(prefix: str, pid: int | None) -> Tools:
        return Tools(Client(prefix, pid, stall=args.stall), log, helper=helper, cache=cache)
    return make


def pool_of(args, log: CallLog, project, *, named: bool = False) -> Pool:
    """The agents this run sees (--prefix and --pid filter them), with the project's names where it serves."""
    pool = Pool(tools_maker(args, log), prefix=args.prefix, pid=args.pid, named=named)
    if project is not None:
        pool.names, pool.serves = project.names, project.serves
    return pool


async def command(args) -> int:
    project = getattr(args, 'loaded_project', None)
    pool = pool_of(args, CallLog(args.log, client='cli'), project)
    try:
        if args.command in ('tool', 'status'):
            from ..mcp.server import Dispatch
            answer = (await call_tool(args, pool) if args.command == 'tool' else
                      await Dispatch(pool, project=project).call('status', {'target': args.target}))
            if isinstance(answer, int):
                return answer
            print(answer.text)
            return 0 if answer.ok else 1
        try:
            tools = await pool.resolve(args.target)
        except TargetError as error:
            if args.command == 'ida-workspace' and args.save and args.target is None and not await pool.agents():
                tools = pool.detached_tools()   # a save alone needs no agent
            else:
                print(refusal('agent', str(error)))
                return 1
        return await _command(args, tools, tools.client)
    finally:
        await pool.close()


async def _command(args, tools, client) -> int:
    engine = engines.command(args.command)
    if engine is not None:
        answer = await engine.run(args, tools, client)
        if isinstance(answer, int):
            return answer
    elif args.command == 'verb':
        project = args.loaded_project
        verb = project.verbs.get(args.name) if project else None
        if verb is None:
            known = ', '.join(project.verbs) if project and project.verbs else 'none (give --project)'
            usage(f'no host verb {args.name!r}; verbs: {known}')
            return 2
        if not project.serves(tools.target):
            print(refusal('runtime', f'{args.name} is a host verb for {", ".join(project.targets)}, not '
                                     f'{tools.target.label}: name one of those with --target'))
            return 1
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
    elif args.command == 'mod' and args.mod_command == 'start':
        answer = await tools.mod_start(args.mod_name, file=args.files, replace=args.replace)
    elif args.command == 'mod' and args.mod_command == 'stop':
        answer = await tools.mod_stop('*' if args.all else args.name)
    elif args.command == 'mod':
        answer = await tools.mod_list(args.name)
    elif args.command == 'ida-workspace':
        answer = await tools.ida_workspace(mode='fresh' if args.fresh else 'shared',
                                           seed=args.seed if args.fresh else None, addr=args.addr, save=args.save,
                                           module=args.module, max_chars=args.max_chars)
    elif args.command == 'run':
        rest = list(args.rest)
        files = list(args.file)
        if args.chunk is None:
            if not rest:
                usage('run needs <file.lua> or -e <chunk>')
                return 2
            files.append(rest.pop(0))
        # -e with files: a preamble, run first; the files' last gives the result. Alone it is the chunk.
        preamble, chunk = (args.chunk, None) if files and args.chunk is not None else (None, args.chunk)
        answer = await tools.lua('cli_run', chunk=chunk, preamble=preamble, file=files or None,
                                 args=[parse_arg(text) for text in rest], mutating=args.write,
                                 timeout=args.timeout, max_chars=args.max_chars, deadline_us=args.deadline_us,
                                 max_rows=args.max_rows, max_bytes=args.max_bytes)
    else:
        answer = await tools.describe(args.filter, examples=args.examples, max_chars=args.max_chars)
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


def lost_sessions(pool: Pool):
    """A worker the front restarted: the sessions its clients named before (REAGENTLIVE_LOST_SESSIONS), so the
    first call naming one says it is new and why."""
    try:
        lost = json.loads(os.environ.get('REAGENTLIVE_LOST_SESSIONS') or '{}')
        pool.lost.update(dict.fromkeys(lost.get('sessions') or [], str(lost.get('why') or DROPPED)))
    except (ValueError, AttributeError, TypeError):
        pass


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    args = parser().parse_args(argv)
    if args.command == 'mcp':
        if args.target is not None:
            usage('mcp: --target is per call (each tool takes target); --prefix and --pid filter the agents')
            return 2
        project = load_project(args)
        if not args.worker and not args.no_reload:
            from ..mcp import front
            return front.main(argv, args.project)
        import functools

        import anyio

        from ..mcp import build, serve
        pool = pool_of(args, CallLog(args.log, client='mcp'), project, named=True)
        if args.worker:
            lost_sessions(pool)
        pool.loaded, pool.reload = identity.Loaded(args.project), 'auto' if args.worker else 'off'
        server = build(pool, read_only=args.read_only, name=args.name, project=project, worker=args.worker)
        anyio.run(functools.partial(serve, server, pool, ParentWatch(), worker=args.worker),
                  backend_options={'loop_factory': runtime.Loop})
        return 0
    utf8_output()
    if args.command == 'console':
        if args.close_with_game and (args.prefix is None or args.pid is None):
            usage('console: --close-with-game needs --prefix and --pid')
            return 2
        return console.run(args.prefix, args.pid, as_json=args.json, details=args.details, verbose=args.verbose,
                           close_with_game=args.close_with_game)
    if args.command == 'mod' and args.mod_command == 'start':
        args.mod_name = args.name or Path(args.files[-1]).stem
        missing = [file for file in args.files if not Path(file).is_file()]
        if missing:
            usage(f'mod start: no file {missing[0]!r}')
            return 2
    if args.command == 'mod' and args.mod_command == 'stop' and args.all == (args.name is not None):
        usage('mod stop: give a name or --all')
        return 2
    args.loaded_project = load_project(args)  # its lua/ joins the scripts describe lists
    return runtime.run(command(args))
