"""python -m reagentlive: the CLI and the MCP server's entry point.

    python -m reagentlive mcp [--read-only]
    python -m reagentlive tool <name> [key=value...] [--json OBJ] [--write]   any MCP tool by name (tool --list: all)
    python -m reagentlive console [--prefix P] [--pid N] [--details] [--json] [--verbose] [--close-with-game]
                                                     watch every agent read-only (console.py)

Setup is its own entry point: `python -m reagentlive.setup`.

`tool` reaches every tool the MCP server lists through the server's own dispatch (mcp/server.py Dispatch),
so there is no CLI subcommand per tool and a new tool needs no CLI code: `tool lua_read file=x.lua`,
`tool mod_start name=m file=m.lua --write`. Its args are key=value (a dotted key nests; a value is JSON when
it parses and the tool's schema takes more than text, else text) and/or --json (one object; pairs add to it).
It is read-only unless --write: a writing tool (lua_write, mod_start) is refused without it.

`mcp` and `tool` take --target (the agent: its exe name without .exe, its pid or prefix:pid; may be left out
with one agent live; verbs/targets.py), --prefix and --pid (filters: only agents under that prefix or in that
process count), and --project (a host's scripts folder and names). A CLI run is its own connection, so a
session it names ends with it. Every command prints one JSON document, as the MCP tools answer (a usage error
too: {"error": {"kind": "usage", ...}}). Exit codes: 0 answered, 1 the call failed, 2 a usage error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from ..budget.result import refusal
from ..client.client import DROPPED, DEFAULT_STALL, Client
from ..client.snapshot import SnapshotCache
from ..code.helper import Helper
from .. import identity, runtime
from ..log import CallLog
from ..runtime import ParentWatch
from ..verbs import Tools
from ..verbs.targets import Pool
from . import console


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
    common.add_argument('--project', default=None, help="a host's folder: its lua/ scripts and names")
    common.add_argument('--log', default=None, help='the JSONL call log (default REAGENTLIVE_LOG, else logs under REAGENTLIVE_HOME or ~/.reagentlive; "" none)')
    top = Parser(prog='python -m reagentlive', description=__doc__.split('\n\n')[0])
    commands = top.add_subparsers(dest='command', required=True)
    tool = commands.add_parser('tool', parents=[common], help='call any MCP tool by name')
    tool.add_argument('name', nargs='?', help='the tool (tool --list names them)')
    tool.add_argument('pairs', nargs='*', metavar='key=value', help="the tool's args")
    tool.add_argument('--json', dest='arguments', default=None, help='the args as one JSON object')
    tool.add_argument('--list', action='store_true', help='every tool: name, description and input schema')
    tool.add_argument('--write', action='store_true',
                      help='allow the writing tools (lua_write, mod_start); without it, read-only')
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
    mcp = commands.add_parser('mcp', parents=[common], help='serve the MCP tools on stdio')
    mcp.add_argument('--read-only', action='store_true', help='serve no lua_write')
    mcp.add_argument('--name', default='reagentlive', help='the server name clients show')
    mcp.add_argument('--no-reload', action='store_true',
                     help='serve in one process: a change to the Python needs a server restart (default: a front '
                          'process restarts the tools when their Python changes, or on the reload tool)')
    mcp.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)   # started by the front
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
    """The --project folder, or None; exits 2 on a broken one (its names are checked at start)."""
    if not args.project:
        return None
    from ..verbs.project import ProjectError, load
    try:
        return load(args.project)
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
    """`tool`: one MCP tool through the server's dispatch."""
    pool = pool_of(args, CallLog(args.log, client='cli'), args.loaded_project)
    try:
        answer = await call_tool(args, pool)
        if isinstance(answer, int):
            return answer
        print(answer.text)
        return 0 if answer.ok else 1
    finally:
        await pool.close()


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
    args.loaded_project = load_project(args)  # its lua/ joins the scripts describe lists
    return runtime.run(command(args))
