"""The Unreal CLI commands, each an engines.Command over a verb in verbs.py (ranks place them among the
core's commands, engines.py):

    python -m reagentlive game-thread [state|find|arm|off] [--force] [--wait-ms N]
    python -m reagentlive capture [--out DIR] [--sample N]   the ue tests' fixture from a live engine
    python -m reagentlive export-labels --file PATH [--module NAME] [--kinds exec,vtable]
    python -m reagentlive export-layout --file PATH [--closure N] TYPE...
    python -m reagentlive sdk-dump [--timeout S] [--no-functions] [--file F]   every loaded type into <home>/sdk/<build key>.jsonl (merged), or F (fresh)
    python -m reagentlive assets-export [--match T] [--max N] CLASS...   live objects to <home>/assets/<build key>/
"""
from __future__ import annotations

import json

from ..budget import DEFAULT_MAX_CHARS
from ..budget.result import refusal
from ..engines import Command
from . import verbs


def _game_thread(commands, common):
    gt = commands.add_parser('game-thread', parents=[common],
                             help='inspect, check, arm or disarm the Unreal game-thread Draw hook')
    gt.add_argument('action', nargs='?', choices=('state', 'find', 'arm', 'off'), default='state')
    gt.add_argument('--force', action='store_true', help='override a failed entry check on arm')
    gt.add_argument('--wait-ms', type=int, default=2000, help='ms to wait for find/arm (default 2000)')
    gt.add_argument('--timeout', type=float, default=None)


def _capture(commands, common):
    capture = commands.add_parser('capture', parents=[common],
                                  help="save the ue tests' captured image (needs ue ready, on an engine tick)")
    capture.add_argument('--out', default=None, help='the root folder (default REAGENTLIVE_HOME, else %%USERPROFILE%%\\.reagentlive)')
    capture.add_argument('--sample', type=int, default=2000, help='objects sampled across the table (default 2000)')


async def _run_capture(args, tools, client) -> int:
    from .capture import CopyFailed, capture_fixture
    try:
        summary = await capture_fixture(client, args.out, sample=args.sample)
    except CopyFailed as error:
        print(refusal('fault', f'capture failed: {error}'))
        return 1
    print(json.dumps(summary))
    return 0


def _export_labels(commands, common):
    exp_labels = commands.add_parser('export-labels', parents=[common],
                                     help='export reflected exec/vtable labels into a labels JSONL file')
    exp_labels.add_argument('--file', required=True, help='destination labels JSONL file (merged in place)')
    exp_labels.add_argument('--module', default=None, help='module name or base (default: main module)')
    exp_labels.add_argument('--kinds', default='exec,vtable', help='comma-separated kinds: exec,vtable')
    exp_labels.add_argument('--timeout', type=float, default=None, help='seconds per export call (default 300)')
    exp_labels.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')


def _export_layout(commands, common):
    exp_layout = commands.add_parser('export-layout', parents=[common],
                                     help='export reflected classes, structs, fields and enums into a layout JSONL file')
    exp_layout.add_argument('--file', required=True, help='destination layout JSONL file')
    exp_layout.add_argument('--closure', type=int, default=None, help='follow super chains and field references N steps')
    exp_layout.add_argument('--timeout', type=float, default=None, help='seconds per export batch (default 180)')
    exp_layout.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    exp_layout.add_argument('types', nargs='+', help='class, struct or enum names to export')


def _sdk_dump(commands, common):
    sdk = commands.add_parser('sdk-dump', parents=[common],
                              help="walk every loaded class, struct and enum into this build's SDK file (merged)")
    sdk.add_argument('--timeout', type=float, default=None, help='seconds per page of the walk (default 120)')
    sdk.add_argument('--no-functions', dest='functions', action='store_false',
                     help="leave out each class's functions (kept from an earlier dump)")
    sdk.add_argument('--file', default=None, help="write a fresh, unmerged file here instead of the build's SDK file")
    sdk.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')


def _assets_export(commands, common):
    assets = commands.add_parser('assets-export', parents=[common],
                                 help="each live object of the classes to its own JSON file (this build's folder)")
    assets.add_argument('--match', default=None, help='only objects whose name holds this text (any case)')
    assets.add_argument('--max', type=int, default=None, help='objects written at most (default and cap 2000)')
    assets.add_argument('--timeout', type=float, default=None, help='seconds per call (default 120)')
    assets.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='result budget (0: none)')
    assets.add_argument('classes', nargs='+', help='class names (subclasses count)')


COMMANDS = (
    Command('game-thread', 20, _game_thread,
            lambda args, tools, client: verbs.game_thread(tools, args.action, force=args.force, wait_ms=args.wait_ms,
                                                          timeout=args.timeout)),
    Command('capture', 40, _capture, _run_capture),
    Command('export-labels', 60, _export_labels,
            lambda args, tools, client: verbs.export_labels(tools, args.file, module=args.module, kinds=args.kinds,
                                                            timeout=args.timeout, max_chars=args.max_chars)),
    Command('export-layout', 61, _export_layout,
            lambda args, tools, client: verbs.export_layout(tools, args.file, args.types, closure=args.closure,
                                                            timeout=args.timeout, max_chars=args.max_chars)),
    Command('sdk-dump', 62, _sdk_dump,
            lambda args, tools, client: verbs.sdk_dump(tools, timeout=args.timeout, functions=args.functions,
                                                       file=args.file, max_chars=args.max_chars)),
    Command('assets-export', 63, _assets_export,
            lambda args, tools, client: verbs.assets_export(tools, args.classes, match=args.match, max=args.max,
                                                            timeout=args.timeout, max_chars=args.max_chars)),
)
