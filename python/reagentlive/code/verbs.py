"""The code verbs on the helper: what each call sends and how its answer is read.

    code = CodeTools(client)              # its own Helper and the shared SnapshotCache
    answer = await code.call('disasm', {'addr': '0x7ff6...', 'count': 8})
    answer.text, answer.ok

Per call:

1. the target's modules (`mem.modules()`, the process's image first);
2. a snapshot of each module the call touches: the one holding each address
   argument (`addr`, `expect`, `view.cursor`), each module named (`module`, a
   `sig-check` file's lines), and the main module where the verb defaults to it
   (`disp-scan`, `sig-check`, the labels verbs). Streamed once per build into
   the cache, then reused (`client/snapshot.py`);
3. live ranges, fetched through the DLL (`mem.copy`) as whole pages with the
   unreadable ones left out: the call's `live` ranges (code that changes at run
   time), and for `xrefs` the scanned module's writable sections (a snapshot's
   data is as old as the snapshot), up to `LIVE_CAP`;
4. the helper's answer, rendered through the result budget like any result, with no address keys:
   the helper writes its addresses as "0x..." text itself.
   A snapshot the helper refuses (`unavailable`, reason `snapshot`: evicted
   under it, or not this load's) is discarded, streamed again, and the call
   asked once more.

The paged verbs (`xrefs`, `touches`, `vcalls`) answer every row; this client pages them (view {cursor,
limit}). A first page (no view.cursor) runs the query; a later page of the same query (target, modules with
their timestamps, arguments) reads the whole answer the first one kept (the last `PAGE_CACHE` queries) while
the snapshots it read are as they were (each sidecar's write time and size: a refresh that filled holes
rewrites it), so paging never scans again and the pages agree. A query with live ranges is never kept: its
bytes may change between pages.

Per-verb timeouts (`TIMEOUTS`) bound the helper's answer, not the streaming;
`labels-sign` is unbounded, as its frozen loop runs to its end.

With the host's labels files (`labels`, from its names config: names.py), `disasm`, `xrefs`, `touches` and
`disp-scan` name the addresses they show: beside each "0x..." value a label names, `label` (for `address`)
or `<key>_label`. Only this build's signed rows (module, image size and timestamp of a snapshot the call
read) whose signature `labels-check` finds where the row says: the first answer showing one checks the
file for that build in one helper pass, kept per build and file version.

Labels follow a patch by themselves: the first call that reads a module's snapshot when a labels file holds
signed rows of that module for other builds and none for this one runs `labels-port` on the file once (under
the file's lock, ida_store.labels_lock) and says what it ported in a notice. The build's store manifest
(ida_store) records it, so no later process ports that file for that build again; `labels-port` itself only
adds rows, so a port never rewrites one already there.
"""
from __future__ import annotations

import copy
import json
import os
import re
import time
from dataclasses import dataclass, replace

from ..budget import DEFAULT_MAX_CHARS, DEFAULT_OPTIONS, Options, display, render
from ..budget.render import dumps
from ..client.client import Client, Outcome, failed
from ..client.connection import CallFailed
from ..client.snapshot import REFRESH_CAP, CopyFailed, SnapshotCache, copy_range, refresh
from .. import ida_store, labels
from ..log import CallLog
from .helper import Helper

PAGE = 0x1000
LIVE_CAP = 64 << 20       # live bytes one call sends at most; past it the rest reads from the snapshot
REFRESH_EVERY = 5.0       # seconds between two checks of one snapshot's holes in a process
THUNK_READS = 4096        # stub pointers one xrefs reads live at most (the helper caps its reads list the same)
READ_SPANS = """local spans = ...
local out = {}
for i = 1, #spans, 2 do
  local a, n = spans[i], spans[i + 1]
  out[#out + 1] = mem.readable(a, n) and rl.bin(mem.read(a, n)) or false
  if rl.budget_us() < 1000 then rl.yield() end
end
return out"""
MODULES_CHUNK = 'return mem.modules()'
MODULES_LISTED = 40       # loaded module names an unknown-module error lists
SECTIONS_CHUNK = 'local m = ...\nreturn mem.sections(m)'
TIMEOUTS = {'disasm': 60.0, 'sig-bytes': 60.0, 'touches': 120.0, 'disp-scan': 120.0, 'vcalls': 120.0, 'xrefs': 300.0,
            'sig-check': 300.0, 'labels-check': 600.0, 'labels-port': 600.0, 'labels-sign': None}
VERBS = tuple(TIMEOUTS)
MAIN_DEFAULT = {'disp-scan', 'vcalls', 'sig-check', 'labels-sign', 'labels-port', 'labels-check'}
PATH_KEYS = (('file',), ('save', 'file'), ('save', 'labels'))
XREFS_LIMIT = 64          # rows per page of a PAGED verb by default (view.limit; 0: all)
PAGED = frozenset({'xrefs', 'vcalls', 'touches'})   # the verbs whose rows this client pages (view {cursor, limit})
PAGE_CACHE = 4            # paged queries whose whole answer this client keeps for their later pages
NOTED = frozenset({'touches', 'disp-scan', 'vcalls'})   # the verbs whose `note` leads the notices
LABELLED = frozenset({'disasm', 'xrefs', 'touches', 'disp-scan', 'vcalls'})   # the verbs whose addresses get label names
_HEX_TEXT = re.compile(r'0x[0-9a-fA-F]{1,16}')
DISASM_ROOM = 1000        # characters a disasm page leaves under max_chars for the status, notices and keys
# How each verb narrows a result too big for max_chars (the digest's way on: these tools keep no session).
HINT = 'narrow the arguments'
HINTS = {'disasm': 'give a smaller count, or page with view {cursor: next_cursor}',
         'xrefs': 'page the rows with view {limit, cursor: next_cursor}, or name module',
         'disp-scan': 'page with view {limit, cursor: next_cursor}, or give fewer offsets or bases',
         'vcalls': 'page the rows with view {limit, cursor: next_cursor}',
         'labels-check': 'give view {limit}, or status (the kinds of rows to keep)',
         'touches': 'page the rows with view {limit, cursor: next_cursor}, or give fewer offsets, a smaller range, '
                    'an access or bases'}


def _wants_port(path: str, build: dict) -> bool:
    """Whether a labels file holds signed rows of the build's module for other builds and none of this build."""
    try:
        with open(path, encoding='utf-8') as handle:
            rows = [row for row in map(labels.parse, handle) if row is not None]
    except OSError:
        return False
    module = build['module'].lower()
    mine = [row for row in rows if str(row.get('module', '')).lower() == module]
    if any(labels.of_build(row, None, build['module_size'], build['timestamp']) for row in mine):
        return False
    return any('sig' in row for row in mine)


@dataclass
class Answer:
    text: str
    ok: bool
    record: dict | None = None


def _number(value) -> int | None:
    """The one number reader of every address, size and count, as the helper's: an integer, a float that is a
    whole number (some JSON writers send integers so), or decimal or "0x..." text (spaces around it ignored, and
    one pair of double quotes: some MCP clients pass a union-typed argument's text with the quotes it was written
    with)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if len(text) >= 2 and text[0] == text[-1] == '"':
            text = text[1:-1]
        try:
            return int(text, 16) if text[:2].lower() == '0x' else int(text, 10)
        except ValueError:
            return None
    return None


def address_of(value, modules: list[dict], key: str = 'addr') -> int:
    """An address argument in any of its forms, as the helper reads them: a number, "0x..." text, {module, rva}
    or {base, offset} (module "base" is the main one). Raises CallFailed('validation') saying what it got."""
    shown = json.dumps(value, default=str)[:60]
    if isinstance(value, dict):
        if 'module' in value:
            module = _loaded(value['module'], modules) if isinstance(value['module'], str) else None
            rva = _number(value.get('rva'))
            if module is None or rva is None or rva < 0:
                raise CallFailed('validation', f'{key}: {{module, rva}} takes a module name and a number or "0x..." '
                                               f'rva; got {shown}')
            if rva >= module['size']:
                raise CallFailed('validation', f'{key}: rva {rva:#x} is past the image of {module["name"]} '
                                               f'({module["size"]:#x} bytes)')
            return module['base'] + rva
        if 'base' in value:
            base = address_of(value['base'], modules, f'{key}.base')
            offset = _number(value.get('offset', 0))
            if offset is None:
                raise CallFailed('validation', f'{key}.offset: a number or "0x..." text; got {shown}')
            return base + offset
    at = _number(value)
    if at is None or at < 0:
        raise CallFailed('validation', f'{key}: an address is a number, "0x..." text, {{module, rva}} or '
                                       f'{{base, offset}}; got {shown}')
    return at


def _named(name: str, modules: list[dict]) -> dict | None:
    if name == 'base':
        return modules[0] if modules else None
    return next((m for m in modules if m['name'].lower() == name.lower()), None)


def _holding(address: int, modules: list[dict]) -> dict | None:
    return next((m for m in modules if m['base'] <= address < m['base'] + m['size']), None)


def _loaded(name: str, modules: list[dict]) -> dict:
    """The module named `name`; raises listing the loaded ones when none is."""
    found = _named(name, modules)
    if found is None:
        names = [m['name'] for m in modules]
        shown = ', '.join(names[:MODULES_LISTED]) + (f', ... ({len(names)} in all)' if len(names) > MODULES_LISTED else '')
        raise CallFailed('module', f'no loaded module named {name!r}; loaded (the main one first, the default when '
                                   f'module is left out): {shown}')
    return found


def touched(verb: str, args: dict, modules: list[dict]) -> list[dict]:
    """The modules a call reads, the main one first when it is among them. A module named and not loaded
    raises with the loaded names."""
    out: list[dict] = []

    def add(module):
        if module is not None and module not in out:
            out.append(module)

    def address(value):
        if isinstance(value, dict) and isinstance(value.get('module'), str):
            add(_loaded(value['module'], modules))   # an unknown name raises with the loaded ones
            return
        try:
            add(_holding(address_of(value, modules), modules))
        except CallFailed:
            pass   # the helper refuses it, saying why
    for key in ('addr', 'expect', 'vtable'):
        address(args.get(key))
    view = args.get('view')
    if isinstance(view, dict) and verb not in PAGED:
        address(view.get('cursor'))
    if isinstance(args.get('module'), str):
        add(_loaded(args['module'], modules))
    elif verb in MAIN_DEFAULT and modules:
        if verb == 'sig-check' and isinstance(args.get('file'), str):
            for name in _file_modules(args['file']):
                add(_named(name, modules) if name else modules[0])
        else:
            add(modules[0])
    return sorted(out, key=lambda m: modules.index(m))


def _file_modules(path: str) -> list[str]:
    """The modules a signatures file's lines name ('' for a line naming none: the main module)."""
    names = []
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                name = row.get('module', '') if isinstance(row, dict) else ''
                if isinstance(name, str) and name not in names:
                    names.append(name)
    except OSError:
        pass   # the helper says why it cannot read the file
    return names


def _snapshots_state(snapshots: list) -> tuple:
    """The snapshots' state as their sidecars show it: each one's write time and size (None when gone)."""
    out = []
    for snap in snapshots:
        try:
            info = os.stat(snap.meta_path)
            out.append((snap.meta_path, info.st_mtime_ns, info.st_size))
        except OSError:
            out.append((snap.meta_path, None))
    return tuple(out)


def _view(view, verb: str = 'xrefs') -> tuple[int, int]:
    """A paged verb's view {cursor, limit}: the first row (a next_cursor) and the rows at most (0: all)."""
    view = view or {}
    if not isinstance(view, dict) or set(view) - {'cursor', 'limit'}:
        raise CallFailed('runtime', f'{verb}: view takes {{cursor, limit}}')
    cursor, limit = _number(view.get('cursor', 0)), _number(view.get('limit', XREFS_LIMIT))
    if cursor is None or limit is None or cursor < 0 or limit < 0:
        raise CallFailed('runtime', f'{verb}: view.cursor and view.limit are numbers, 0 or more')
    return cursor, limit


def _page(value, cursor: int, limit: int):
    """A paged verb's rows from cursor, at most limit, with next_cursor when more follow; its counts (xrefs'
    kinds, vcalls' ranks) still count all."""
    if not isinstance(value, dict) or not isinstance(value.get('rows'), list):
        return value
    rows = value['rows']
    end = len(rows) if limit == 0 else min(len(rows), cursor + limit)
    out = dict(value, rows=rows[cursor:end], total_rows=len(rows))
    if end < len(rows):
        out['next_cursor'] = end
    return out


def _absolute(args: dict) -> dict:
    """Paths relative to this client's folder, as the helper (another process) must read them."""
    args = json.loads(json.dumps(args))
    for keys in PATH_KEYS:
        holder = args
        for key in keys[:-1]:
            holder = holder.get(key) if isinstance(holder, dict) else None
        if isinstance(holder, dict) and isinstance(holder.get(keys[-1]), str) and holder[keys[-1]]:
            holder[keys[-1]] = os.path.abspath(holder[keys[-1]])
    return args


def pages(ranges) -> list[tuple[int, int]]:
    """(address, length) ranges as whole pages, merged where they touch: [(start, end)]."""
    spans = sorted((address & ~(PAGE - 1), (address + length + PAGE - 1) & ~(PAGE - 1))
                   for address, length in ranges if length > 0)
    out: list[list[int]] = []
    for start, end in spans:
        if out and start <= out[-1][1]:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return [(start, end) for start, end in out]


def parse_live(live, modules: list[dict] | None = None) -> list[tuple[int, int]]:
    """The `live` argument: [[address, length], ...] or [{address, length}, ...]; each address in any form
    `address_of` takes ({module, rva} needs `modules`), each length a number or "0x..." text."""
    out = []
    if live is not None and not isinstance(live, (list, tuple)):
        raise CallFailed('validation', f'live: a list of [address, length] ranges; got {json.dumps(live, default=str)[:60]}')
    for item in live or []:
        if isinstance(item, dict) and 'address' in item:
            address, length = item.get('address'), item.get('length')
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            address, length = item
        else:
            raise CallFailed('validation', f'live: each range is [address, length] or {{address, length}}, not {item!r}')
        address, length = address_of(address, modules or [], 'live address'), _number(length)
        if length is None or length <= 0 or address <= 0:
            raise CallFailed('validation', f'live: {item!r} is not an address and a length above 0')
        out.append((address, length))
    return out


def outside_note(address: int, given, modules: list[dict]) -> str:
    """What an address in no loaded module is not: the main module's range, and when the number reads like an
    RVA of it (or its digits, read as decimal, do) how to pass that instead."""
    text = f'{address:#x} is in no loaded module'
    main = modules[0] if modules else None
    if main is None:
        return text
    end = main['base'] + main['size']
    text += f' (the main one, {main["name"]}, spans {main["base"]:#x}..{end:#x})'
    rva = {'module': main['name'], 'rva': None}
    if address < main['size']:
        rva['rva'] = f'{address:#x}'
        text += f'; as an RVA it lies in {main["name"]}: pass addr {json.dumps(rva)}'
    digits = given[2:] if isinstance(given, str) and given[:2].lower() == '0x' else None
    if digits and digits.isdigit() and int(digits, 10) < main['size']:
        rva['rva'] = f'{int(digits, 10):#x}'
        text += (f'; its digits read as decimal ({digits}) are {int(digits, 10):#x}, an RVA of {main["name"]}: '
                 f'was it decimal? pass addr {json.dumps(rva)}')
    return text


def explain_stop(value: dict, snapshots: list, live, notices: list[str], modules: list[dict] | None = None,
                 given=None):
    """A disasm the helper stopped at a page it could not read or decode: a page the snapshot had no bytes for
    (a no-access region, protected or packed code, stays so until the target itself runs it; a live read
    fails the same way), or an address in no loaded module."""
    stop = value.get('stop')
    if not isinstance(stop, str) or not (stop.startswith('unreadable') or stop == 'undecodable'):
        return
    end = value.get('end') if isinstance(value.get('end'), dict) else {}
    address = _number(end.get('address')) if end.get('address') is not None else _number(value.get('address'))
    if address is None:
        return
    page = address & ~(PAGE - 1)
    in_live = any(start <= address < start + length for start, length in parse_live(live, modules))
    in_module = any(m['base'] <= address < m['base'] + m['size'] for m in modules or []) if modules is not None \
        else any(snap.base <= address < snap.base + snap.size for snap in snapshots)
    if not in_module and (stop == 'undecodable' or not value.get('rows')):
        if any(note.startswith(f'{address:#x} is in no loaded module') for note in notices):
            return   # the live read's notice already says so
        notices.append(f'disasm stopped at {address:#x} ({stop}): ' + outside_note(address, given, modules or []) +
                       ', so these bytes need not be code')
        return
    if stop == 'undecodable':
        return
    in_hole = any(snap.base + rva <= address < snap.base + rva + length
                  for snap in snapshots for rva, length in snap.unreadable)
    around = ('read around it instead: its callers or callees on readable pages (xrefs on its start, disasm '
              'there), the Blueprint bytecode of a script function (script), or the data it uses (get, peek)')
    if in_live:
        notices.append(f'disasm stopped at {address:#x}: the live read of that page failed too, so the target '
                       f'still keeps it unreadable (a no-access region stays so until the game itself runs code '
                       f'there; lua_read mem.region({page:#x}) shows its protection); {around}')
    elif in_hole:
        notices.append(f'disasm stopped at {address:#x}: the page was no-access when the snapshot was copied and '
                       f'still was at the check this call made (each code call fills in the holes the target has made '
                       f'readable since). A no-access region (protected or packed code) stays so until the game '
                       f'itself runs code there; lua_read mem.region({page:#x}) shows its protection. Meanwhile '
                       f'{around}')


def explain_bounds(value: dict, args: dict, notices: list[str]):
    """A `whole` listing's bounds, first among the notices. `inside`: the address asked lies inside the function
    listed from its start (pdata or analysis). `bounds analysis`: a notice only when the function touched a
    snapshot hole (`coverage`). `bounds unplaced`: nothing places a function (no known start holds the address,
    or its code could not be analysed): listed from the address, no function claimed. A page asked with
    view.cursor gets none."""
    view = args.get('view')
    if isinstance(view, dict) and 'cursor' in view:
        return
    address = _number(value.get('address'))
    function = value.get('function') if isinstance(value.get('function'), dict) else {}
    if address is None:
        return
    inside = _number(value.get('inside'))
    if inside is not None:
        notices.insert(0, f'disasm whole: {inside:#x} lies inside the function at {address:#x} (bounds '
                          f'{value.get("bounds")}{", start_sure " + str(function["start_sure"]) if function.get("start_sure") else ""}), '
                          f'so it is listed from that start; view {{cursor: "{inside:#x}"}} lists from {inside:#x} '
                          f'itself')
    if value.get('bounds') == 'unplaced':
        end = ('to where the code analysed from it ends' if value.get('stop') == 'flow end'
               else 'to the first end no forward branch passes')
        notices.insert(0, f'disasm whole at {address:#x} (bounds unplaced): no function could be placed there (no '
                          f'known start: call target, code pointer or export, holds it, or its code could not be '
                          f'analysed), so it is listed from the address {end}. It may start mid-function, and its '
                          f"size is the listing's, not a function's. xrefs on the address or a start before it, or "
                          f'start: true on a start you know, gives the whole function')
        return
    chunks = value.get('chunks') if value.get('bounds') == 'pdata' and 'rows' in value else None
    if isinstance(chunks, list) and chunks:
        shown = ', '.join(f'{c.get("start")}..{c.get("end")}' for c in chunks[:4] if isinstance(c, dict))
        more = f' (+{len(chunks) - 4} more)' if len(chunks) > 4 else ''
        notices.insert(0, f'disasm whole at {address:#x}: the function has far chunks (chained exception-table '
                          f'entries elsewhere) the listing leaves out: {shown}{more}. The same call with view '
                          f'{{cursor: start}} lists one; save writes them all')
    if value.get('bounds') == 'analysis' and function.get('coverage'):
        notices.insert(0, f'disasm whole at {address:#x} (bounds analysis): the function touches a snapshot hole '
                          f'(coverage {function["coverage"]}: {function.get("coverage_why", "")}): its blocks may '
                          f'stop short or hold missing bytes')


def explain_near(value, notices: list[str]):
    """xrefs found nothing on an address no exception-table entry starts: the calls and jumps landing near it
    (`near_starts`) name likelier starts (the address may lie inside a function, or an analysed start be off)."""
    near = value.get('near_starts') if isinstance(value, dict) else None
    address = _number(value.get('address')) if isinstance(value, dict) else None
    if not near or address is None:
        return
    shown = ', '.join(f'{row["address"]} ({row["distance"]:+d}: {row["calls"]} calls, {row["jumps"]} jumps)'
                      for row in near[:3] if isinstance(row, dict))
    notices.append(f'xrefs: nothing references {address:#x}, but calls or jumps land near it: {shown}. The '
                   f'address may lie inside a function, or a start (start_sure called_once or prelude) be off by a few '
                   f'bytes: try xrefs or disasm whole there')


def explain_before(value, notices: list[str]):
    """lea or mov operands landing a few bytes before the address (`starts_before`, counted as unknown): the
    address lies inside something starting there, such as a string with a prefix byte, whose xrefs list them.
    First when the page has no rows, so it reads as the answer rather than as nothing found."""
    before = value.get('starts_before') if isinstance(value, dict) else None
    address = _number(value.get('address')) if isinstance(value, dict) else None
    if not before or address is None:
        return
    shown = ', '.join(f'{row["address"]} ({row["hits"]} hit{"s" if row["hits"] != 1 else ""}, {row["before"]} '
                      f'byte{"s" if row["before"] != 1 else ""} before)' for row in before if isinstance(row, dict))
    text = (f'xrefs: lea or mov operands land just before {address:#x}, at {shown}: {address:#x} lies inside '
            f'what starts there (a string with a prefix byte, a struct). xrefs that address for those rows; here '
            f'they count as unknown (loose lists them)')
    if value.get('rows'):
        notices.append(text)
    else:
        notices.insert(0, text)


def lift_note(verb: str, value, notices: list[str]):
    """A touches, disp_scan or vcalls `note` (code outside every exception-table entry, same_base finding
    nothing, how vcalls ranks) as the first notice, so it reads before the rows."""
    if isinstance(value, dict) and isinstance(value.get('note'), str):
        notices.insert(0, f'{verb.replace("-", "_")}: {value.pop("note")}')


def explain_holes(verb: str, value, notices: list[str]):
    """A scan whose range held snapshot holes (`holes`: pages no-access when the snapshot was copied and at this
    call's check): what it could not see, so no rows is never read as none."""
    holes = value.get('holes') if isinstance(value, dict) else None
    if not isinstance(holes, dict) or not holes.get('bytes'):
        return
    first = holes.get('first') or [{}]
    notices.append(f'{verb.replace("-", "_")}: {holes["bytes"] / (1 << 20):.2f} MiB of what it scanned '
                   f'({holes.get("ranges")} ranges, the first at {first[0].get("address")}) were no-access pages '
                   f'when the snapshot was copied and still were at the check this call made, so hits there are missing: '
                   f'no rows is not proof of none. Holes fill in by themselves once the game has run code there '
                   f'(a later call checks again); meanwhile follow callers you can see, or read the code around it '
                   f'in IDA (rl.fetch)')


def explain_thunks(value, notices: list[str]):
    """xrefs' calls through jump stubs: how many rows came through one, and the stubs whose target stayed
    unknown (the static tool's job)."""
    thunks = value.get('thunks') if isinstance(value, dict) else None
    if not isinstance(thunks, dict):
        return
    via = sum(1 for row in value.get('rows') or [] if isinstance(row, dict) and 'via' in row)
    reaching = thunks.get('reaching') or []
    if reaching:
        notices.append(f'xrefs: {len(reaching)} jump stubs lead to it ({", ".join(str(t.get("address")) for t in reaching[:4])}'
                       f'{", ..." if len(reaching) > 4 else ""}); {via} rows are calls or jumps through one (`via`: '
                       f'the stub). A stub reads its target from a pointer (thunks.reaching: shape, slot, read live '
                       f'or from the snapshot): a pointer the game changes later moves it')
    # The pointers the helper asked for are the client's business (one live round, _thunk_reads): not shown.
    thunks.pop('reads', None)
    if thunks.get('unresolved'):
        notices.append(f'xrefs: {thunks["unresolved"]} of the {thunks.get("stubs")} jump stubs have a '
                       f'target that could not be read (a pointer unreadable even live, or past the {THUNK_READS} '
                       f'pointers a call reads live), so calls through them are not counted; a stub you meet in '
                       f'code: read it in IDA (rl.fetch the caller)')


def labelled(value, known: dict[int, str], depth: int = 0):
    """value with a label name beside each "0x..." value known names: `label` for `address`, else `<key>_label`."""
    if depth > 16:
        return value
    if isinstance(value, list):
        return [labelled(item, known, depth + 1) for item in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for key, item in value.items():
        out[key] = labelled(item, known, depth + 1)
        if isinstance(item, str) and _HEX_TEXT.fullmatch(item) and int(item, 16) in known:
            name = 'label' if key == 'address' else f'{key}_label'
            if name not in value:
                out[name] = known[int(item, 16)]
    return out


def _most_that_fit(count: int, page, room: int, options: Options) -> int:
    """The most of `count` rows whose page(n) displays within room characters (0: not even one)."""
    lo, hi = 0, count
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(dumps(display(page(mid), options))) <= room:
            lo = mid
        else:
            hi = mid - 1
    return lo


def fit_rows(verb: str, value, cursor: int, max_chars: int, options: Options, notices: list[str]):
    """A paged verb's page (xrefs, touches, vcalls) past max_chars: the first rows that fit, next_cursor at the
    first row left out (view.cursor counts rows), and a notice saying how to get the rest, as fit_disasm does
    for a listing. Within the budget, or when not one row fits (the digest stands for it then): unchanged."""
    rows = value.get('rows') if isinstance(value, dict) else None
    if not max_chars or not isinstance(rows, list) or len(dumps(display(value, options))) <= max_chars:
        return value
    room = max(max_chars - DISASM_ROOM, 0)

    def page(n: int) -> dict:
        out = dict(value, rows=rows[:n])
        if n < len(rows):
            out['next_cursor'] = cursor + n
        return out
    kept = _most_that_fit(len(rows), page, room, options)
    if kept == 0:
        return value
    out = page(kept)
    if 'next_cursor' in out:
        name = verb.replace('-', '_')
        notices.append(f"{name}: {kept} of the page's {len(rows)} rows fit max_chars {max_chars}. For the rest, "
                       f'call {name} again with the same arguments plus view: {{cursor: {out["next_cursor"]}}} '
                       f'(each page gives the next next_cursor)')
    return out


def fit_disasm(value: dict, max_chars: int, options: Options, notices: list[str]) -> dict:
    """A disasm listing past max_chars as a page: the first rows that fit (and the strings they use), next_cursor
    at the first row left out, rows_total, and a notice saying how to list the rest with view. Within the budget,
    or when not one row fits (the digest stands for it then): unchanged."""
    rows = value.get('rows')
    if not max_chars or not isinstance(rows, list) or len(dumps(display(value, options))) <= max_chars:
        return value
    room = max(max_chars - DISASM_ROOM, 0)

    def page(n: int) -> dict:
        kept = {row.get('address') for row in rows[:n] if isinstance(row, dict)}
        out = dict(value, rows=rows[:n], rows_total=len(rows))
        if isinstance(value.get('strings'), list):
            out['strings'] = [s for s in value['strings']
                              if isinstance(s, dict) and kept & set(s.get('at') or [])]
        if n < len(rows) and isinstance(rows[n], dict) and rows[n].get('address') is not None:
            out['next_cursor'] = rows[n]['address']
        return out
    lo = _most_that_fit(len(rows), page, room, options)
    if lo == 0:
        return value
    out = page(lo)
    if 'next_cursor' in out:
        notices.append(f'disasm: {lo} of {len(rows)} instructions fit max_chars {max_chars}. For the rest, call '
                       f'disasm again with the same arguments plus view: {{cursor: "{out["next_cursor"]}"}} (each '
                       f'page gives the next next_cursor); no need to page by hand with count')
    return out


class CodeTools:
    """The code verbs for one client: a helper process and the snapshot cache."""

    def __init__(self, client: Client, log: CallLog | None = None, *, helper: Helper | None = None,
                 cache: SnapshotCache | None = None, max_chars: int = DEFAULT_MAX_CHARS,
                 options: Options = DEFAULT_OPTIONS):
        self.client, self.log = client, log or CallLog(path='')
        self.helper = helper or Helper()
        self.cache = cache or SnapshotCache()
        # The helper writes its addresses as "0x..." text and its numbers as integers, so the key-name rule
        # (for chunk values, whose addresses arrive as integers) would only turn counts into addresses:
        # xrefs' kinds.pointer, a count of pointer hits, under a key that names an address.
        self.max_chars, self.options = max_chars, replace(options, address_keys=frozenset(), address_suffixes=(),
                                                          address_list_keys=frozenset())
        self.target: str | None = None   # the agent each answer names (verbs.Tools.serve)
        self.labels: list[str] = []      # the host's labels files (names.HostNames.labels), when names are on
        self.checked: dict[tuple, dict[int, tuple[str, str]]] = {}   # (file, version, build) -> {rva: (name, kind)}
        self.last_snapshots: list = []   # the snapshots the last request read
        self.ported: set[tuple[str, str]] = set()   # (labels file, build key) this process looked at for a port
        self.refreshed: dict[str, float] = {}   # snapshot path -> when this process last checked its holes
        # A paged query's whole answer (and the snapshots it read, and their state then), by query, the last
        # PAGE_CACHE: a later page (view.cursor past 0) reads it instead of scanning again, so the pages agree.
        self.pages: dict[tuple, tuple[dict, list, tuple]] = {}

    async def _value(self, chunk: str, args=None):
        outcome = await self.client.run(chunk=chunk, args=args or [], timeout=30)
        if not outcome.ok:
            error = outcome.envelope.get('error') or {}
            raise CallFailed(error.get('kind', 'agent'), error.get('message', ''))
        return outcome.envelope.get('value')

    async def _refresh(self, snapshots, notices: list[str]) -> list[dict]:
        """Fills the holes of the snapshots a call reads that the target has made readable since (client/snapshot.py
        `refresh`), at most once every REFRESH_EVERY seconds per snapshot in this process. Returns the filled
        bytes it could not write into a snapshot file, as this call's live pieces."""
        out = []
        for snap in snapshots:
            now = time.monotonic()
            if not snap.unreadable or now - self.refreshed.get(snap.path, -REFRESH_EVERY) < REFRESH_EVERY:
                continue
            self.refreshed[snap.path] = now
            try:
                done = await refresh(self.client, snap)
            except CopyFailed as error:
                notices.append(f'snapshot of {snap.module}: its holes were not checked ({error.message})')
                continue
            if not done.filled:
                continue
            text = (f'snapshot of {snap.module}: {done.filled >> 10} KiB of pages that were no-access when it was '
                    f'copied are readable now and were filled in; {done.left / (1 << 20):.1f} MiB stay unreadable')
            if done.capped:
                text += f' (filled at most {REFRESH_CAP >> 20} MiB a call: the next call goes on)'
            if done.live:
                text += f'; not written into the snapshot file ({done.why}), so read live for this call only'
                out += done.live
            notices.append(text)
        return out

    async def _live(self, verb: str, args: dict, modules: list[dict], wanted: list[dict], live,
                    notices: list[str], pieces: list[dict] = ()) -> tuple[list[dict], list[tuple[int, int]]]:
        """The call's live ranges as whole pages read now, and `pieces` ({address, bytes}: already read) where
        no page covers them."""
        ranges = parse_live(live, modules)
        if verb in ('disasm', 'sig-bytes'):
            at = _number(args.get('addr'))
            if at is not None and at > 0 and _holding(at, modules) is None and not any(
                    start <= at < start + length for start, length in ranges):
                span = max(_number(args.get('len')) or 0, PAGE)
                ranges.append((at, span))
                notices.append(outside_note(at, args.get('addr'), modules) + '; reading live bytes from the target')
        if verb == 'xrefs' and wanted:
            scanned = _named(args['module'], wanted) if isinstance(args.get('module'), str) else None
            scanned = scanned or wanted[0]
            sections = (await self._value(SECTIONS_CHUNK, [scanned['base']])).get('sections') or []
            ranges += [(s['addr'], s['size']) for s in sections if s.get('writable') and s.get('size')]
        out, sent = [], 0
        for start, end in pages(ranges):
            if sent >= LIVE_CAP:
                notices.append(f'live: past {LIVE_CAP >> 20} MiB; {start:#x}..{end:#x} reads from the snapshot')
                continue
            end = min(end, start + LIVE_CAP - sent)
            data, holes = await copy_range(self.client, start, end - start)
            at = start
            for hole, length in holes + [(end, 0)]:
                if hole > at:
                    out.append({'address': at, 'bytes': data[at - start:hole - start]})
                at = max(at, hole + length)
            sent += end - start
        covered = [(piece['address'], piece['address'] + len(piece['bytes'])) for piece in out]
        for piece in pieces:
            start, end = piece['address'], piece['address'] + len(piece['bytes'])
            if not any(lo < end and start < hi for lo, hi in covered):
                out.append(piece)
                covered.append((start, end))
        return out, ranges

    async def _request(self, verb: str, args: dict, live, notices: list[str], timeout: float | None,
                       again: bool = True, pieces: list[dict] = ()) -> dict:
        modules = await self._value(MODULES_CHUNK)
        modules = [{'name': m['name'], 'base': m['base'], 'size': m['size']} for m in modules]
        wanted = touched(verb, args, modules)
        snapshots = {}
        for module in wanted:
            snap = await self.cache.get(self.client, module['base'])
            snapshots[module['base']] = snap
            if not snap.reused:
                notices.append(f'snapshot of {snap.module} ({snap.size / (1 << 20):.1f} MiB) copied in '
                               f'{snap.seconds:.2f} s, kept for later calls')
        entries = []
        for module in modules:
            entry = dict(module)
            snap = snapshots.get(module['base'])
            if snap is not None:
                entry['image'] = snap.path
            entries.append(entry)
        pieces = list(pieces) + await self._refresh(list(snapshots.values()), notices)
        ranges, live_used = await self._live(verb, args, modules, wanted, live, notices, pieces)
        answer = await self.helper.call(verb, args, entries, ranges, timeout=timeout)
        error = answer.get('error') or {}
        if not answer.get('ok') and error.get('kind') == 'unavailable' and error.get('reason') == 'snapshot' \
                and snapshots and again:
            for snap in snapshots.values():
                self.cache.discard(snap)
            notices.append(f'the helper refused a snapshot ({error.get("message", "")}); copied again')
            return await self._request(verb, args, live, notices, timeout, False, pieces)
        if verb == 'disasm' and answer.get('ok') and isinstance(answer.get('value'), dict):
            explain_stop(answer['value'], list(snapshots.values()), live_used, notices, modules, args.get('addr'))
        self.last_snapshots = list(snapshots.values())
        return answer

    async def _thunk_reads(self, args: dict, live, notices: list[str], timeout: float | None, answer: dict) -> dict:
        """xrefs once more with the stub pointers its first answer could not read (`thunks.reads`) read live now:
        one round, at most THUNK_READS pointers. The first answer stands when none reads."""
        thunks = (answer.get('value') or {}).get('thunks') if isinstance(answer.get('value'), dict) else None
        reads = [a for a in map(_number, (thunks or {}).get('reads') or []) if a is not None][:THUNK_READS]
        if not reads:
            return answer
        spans: list[list[int]] = []
        for address in sorted(set(reads)):
            if spans and address <= spans[-1][1]:
                spans[-1][1] = max(spans[-1][1], address + 8)
            else:
                spans.append([address, address + 8])
        flat = [n for start, end in spans for n in (start, end - start)]
        got = await self._value(READ_SPANS, [flat])
        pieces = [{'address': start, 'bytes': data} for (start, _), data in zip(spans, got or [])
                  if isinstance(data, (bytes, bytearray)) and data]
        if not pieces:
            return answer
        again = await self._request('xrefs', args, live, notices, timeout, pieces=pieces)
        return again if again.get('ok') else answer

    async def _query(self, verb: str, args: dict) -> tuple:
        """What a paged query's whole answer depends on, but for the snapshots' state (_snapshots_state): the
        target, its loaded modules (with their build timestamps), the verb and its arguments (without view)."""
        modules = await self._value(MODULES_CHUNK)
        target = self.client.view.pid if self.client.view is not None else self.client.pid
        return (target, tuple((m['name'], m['base'], m['size'], m.get('timestamp')) for m in modules), verb,
                json.dumps(args, sort_keys=True, default=repr))

    async def _known(self, value, snapshots: list, notices: list[str]) -> dict[int, str]:
        """The label names of the addresses value shows: this build's signed rows labels-check finds in place."""
        shown = set()

        def collect(item, depth=0):
            if isinstance(item, str) and _HEX_TEXT.fullmatch(item):
                shown.add(int(item, 16))
            elif depth < 16 and isinstance(item, list):
                for element in item:
                    collect(element, depth + 1)
            elif depth < 16 and isinstance(item, dict):
                for element in item.values():
                    collect(element, depth + 1)
        collect(value)
        best: dict[int, tuple[int, str]] = {}
        for path in self.labels:
            try:
                info = os.stat(path)
                with open(path, encoding='utf-8') as handle:
                    rows = [row for row in map(labels.parse, handle) if row is not None]
            except OSError:
                continue
            for snap in snapshots:
                rvas = set()
                for row in rows:
                    if 'sig' in row and labels.of_build(row, snap.module, snap.size, snap.timestamp)                             and labels.rva(row.get('rva')) is not None:
                        rvas.add(labels.rva(row['rva']))
                if not any(snap.base + rva in shown for rva in rvas):
                    continue
                key = (path, info.st_mtime_ns, info.st_size, snap.key)
                checked = self.checked.get(key)
                if checked is None:
                    answer = await self._request('labels-check', {'file': path, 'module': snap.module}, None, [],
                                                 TIMEOUTS['labels-check'])
                    checked = {}
                    result = answer.get('value') if answer.get('ok') else None
                    for row in (result or {}).get('rows') or []:
                        if isinstance(row, dict) and row.get('status') == 'ok' and _number(row.get('rva')) is not None:
                            checked[_number(row['rva'])] = (str(row.get('name')), str(row.get('kind')))
                    self.checked[key] = checked
                    if result is None:
                        notices.append(f'labels: {path} did not check for {snap.module} '
                                       f'({(answer.get("error") or {}).get("message", "")}); no names from it')
                    else:
                        notices.append(f'labels: {path} checked once for this build of {snap.module}: '
                                       f'{len(checked)} names in place')
                for rva, (name, kind) in checked.items():
                    address = snap.base + rva
                    rank = labels.rank(kind)
                    if address in shown and (address not in best or rank < best[address][0]):
                        best[address] = (rank, name)
        return {address: name for address, (_, name) in best.items()}

    async def port_labels(self, snapshots: list, notices: list[str]) -> list[dict]:
        """Ports each labels file to a build it holds no row of while it holds signed rows of other builds of the
        same module (the module docstring): once per file and build, the result as a notice. Returns the port results
        {path, module, ported, missing, ambiguous} it ran."""
        done = []
        for snap in snapshots:
            build = {'module': snap.module, 'module_size': snap.size, 'timestamp': snap.timestamp}
            for path in self.labels:
                key = (os.path.normcase(os.path.abspath(path)), snap.key)
                if key in self.ported:
                    continue
                self.ported.add(key)
                if not _wants_port(path, build):
                    continue
                store = ida_store.store_dir(build)
                if path in ((ida_store.read_manifest(store) or {}).get('ports') or {}):
                    continue
                kept = self.last_snapshots
                try:
                    with ida_store.labels_lock(path):
                        if not _wants_port(path, build):   # another process ported it meanwhile
                            continue
                        answer = await self._request('labels-port', {'file': path, 'module': snap.module}, None, [],
                                                     TIMEOUTS['labels-port'])
                except ida_store.LockTimeout as error:
                    self.ported.discard(key)
                    notices.append(f'labels: not ported to this build of {snap.module} now: {error}')
                    continue
                finally:
                    self.last_snapshots = kept
                if not answer.get('ok'):
                    notices.append(f'labels: {path} did not port to this build of {snap.module} '
                                   f'({(answer.get("error") or {}).get("message", "")})')
                    continue
                value = answer.get('value') or {}
                result = {'path': path, 'module': snap.module,
                          **{k: value.get(k, 0) for k in ('ported', 'missing', 'ambiguous')}}
                os.makedirs(store, exist_ok=True)
                try:
                    ida_store.update_manifest(store, lambda m: m.setdefault('ports', {}).__setitem__(
                        path, {key: result[key] for key in ('ported', 'missing', 'ambiguous')}))
                except ida_store.LockTimeout:
                    pass   # unrecorded: the file now holds this build's rows, so no later call ports it anyway
                done.append(result)
                notices.append(f'labels: a new build of {snap.module}: ported {result["ported"]} names from older '
                               f'builds into {path} ({result["missing"]} missing, {result["ambiguous"]} ambiguous)')
        return done

    async def call(self, verb: str, args: dict | None = None, *, live=None, timeout: float | None = None,
                   max_chars: int | None = None) -> Answer:
        started = time.monotonic()
        notices: list[str] = []
        try:
            if verb not in TIMEOUTS:
                raise CallFailed('runtime', f'no code verb {verb!r}: {", ".join(VERBS)}')
            args = dict(args or {})
            page = _view(args.pop('view', None), verb) if verb in PAGED else None
            asked = _absolute(args)
            key = await self._query(verb, asked) if page is not None and not live else None
            kept = self.pages.get(key) if key is not None and page[0] else None
            if kept is not None and _snapshots_state(kept[1]) != kept[2]:
                kept = None   # a snapshot changed since (refreshed, evicted): scan again
            if kept is not None:
                self.pages[key] = self.pages.pop(key)   # the most recent last
                answer, self.last_snapshots = copy.deepcopy(kept[0]), list(kept[1])
                notices.append(f'{verb.replace("-", "_")}: this page is from the scan its first page ran; call without '
                               'view.cursor to scan again')
            else:
                answer = await self._request(verb, asked, live, notices, TIMEOUTS[verb] if timeout is None else timeout)
                if verb == 'xrefs' and answer.get('ok'):
                    answer = await self._thunk_reads(asked, live, notices,
                                                     TIMEOUTS[verb] if timeout is None else timeout, answer)
                if key is not None and answer.get('ok'):
                    self.pages.pop(key, None)
                    self.pages[key] = (copy.deepcopy(answer), list(self.last_snapshots),
                                       _snapshots_state(self.last_snapshots))
                    while len(self.pages) > PAGE_CACHE:
                        del self.pages[next(iter(self.pages))]
            if answer.get('ok'):
                explain_holes(verb, answer.get('value'), notices)
                if verb == 'xrefs':
                    explain_thunks(answer.get('value'), notices)
            if page is not None and answer.get('ok'):
                answer['value'] = _page(answer.get('value'), *page)
                explain_near(answer['value'], notices)
                if verb == 'xrefs':
                    explain_before(answer['value'], notices)
            if verb in NOTED and answer.get('ok'):
                lift_note(verb, answer.get('value'), notices)
            if self.labels and answer.get('ok') and self.last_snapshots and not verb.startswith('labels-'):
                await self.port_labels(self.last_snapshots, notices)
            if verb in LABELLED and self.labels and answer.get('ok') and answer.get('value') is not None:
                known = await self._known(answer['value'], self.last_snapshots, notices)
                if known:
                    answer['value'] = labelled(answer['value'], known)
            if page is not None and answer.get('ok'):
                answer['value'] = fit_rows(verb, answer['value'], page[0],
                                           self.max_chars if max_chars is None else max_chars, self.options, notices)
            if verb == 'disasm' and answer.get('ok') and isinstance(answer.get('value'), dict):
                explain_bounds(answer['value'], args, notices)
                answer['value'] = fit_disasm(answer['value'], self.max_chars if max_chars is None else max_chars,
                                             self.options, notices)
            envelope = {'ok': bool(answer.get('ok'))}
            if answer.get('ok'):
                envelope['value'] = answer.get('value')
            else:
                error = answer.get('error') or {}
                envelope['error'] = {'kind': error.get('kind', 'helper'),
                                     'message': error.get('message', '') + (f' ({error["reason"]})'
                                                                            if error.get('reason') else '')}
        except CallFailed as error:
            envelope = failed(0, error.kind, error.message)
        except CopyFailed as error:
            envelope = failed(0, error.kind, f'snapshot: {error.message}')
        outcome = Outcome(envelope, 0, self.client.connection.generation if self.client.connection else None,
                          duration_ms=round((time.monotonic() - started) * 1000, 1), notices=notices)
        rendered = render(envelope, max_chars=self.max_chars if max_chars is None else max_chars, options=self.options,
                          notices=notices, more=HINTS.get(verb, HINT), target=self.target)
        text = rendered.text
        target = self.client.view.pid if self.client.view is not None else self.client.pid
        record = self.log.record(verb.replace('-', '_'), outcome, rendered, target=target)
        return Answer(text, rendered.ok, record)

    async def close(self):
        await self.helper.close()


__all__ = ['Answer', 'CodeTools', 'LIVE_CAP', 'TIMEOUTS', 'VERBS', 'address_of', 'explain_before', 'explain_holes', 'explain_near',
           'explain_stop', 'explain_thunks', 'fit_rows', 'lift_note', 'outside_note', 'pages', 'parse_live', 'touched']
