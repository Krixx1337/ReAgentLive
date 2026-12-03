"""The Unreal analysis tools, each a function of the core's `verbs.Tools` (its client, names and answer)
that runs in Python, not as one chunk, listed by the MCP server through `TOOLS`:

    answer = await verbs.bytecode(tools, 'MyFunction')

`bytecode` reads a Blueprint function's bytecode with one script (lua/ue/bytecode.lua), decodes it here
(kismet.py) and names its operands with a second (lua/ue/bytecode_names.lua). `export_labels`,
`export_layout` and `sdk_dump` run export.py, `assets_export` assets.py: they page and write local files.
"""
from __future__ import annotations

import time

from .._resources import lua_root
from ..client.client import Outcome, convert_args, failed
from ..client.connection import CallFailed
from ..code.verbs import _number
from ..verbs import Answer, Tools
from . import assets, export, kismet

BYTECODE_SCRIPT = str(lua_root() / 'ue' / 'bytecode.lua')
NAMES_SCRIPT = str(lua_root() / 'ue' / 'bytecode_names.lua')

REF_TEXT = ('An object: a ref as results print it ("ue:Class@0x7ff6...#12"), an address ("0x..."), an '
            'exact object name, or a path name ("/Script/Pkg.Default__Class", the path the SDK dump writes).')
BYTECODE_TEXT = ("A Blueprint function's bytecode as statements with offsets, its operands named (properties, "
               "functions with their owner, names); an uber graph read whole adds the events entering it. object: "
               "the function, or an object or class with function its name (Owner:Name picks one). entry: one event "
               "(a statement start), the statements reachable from that offset (gotos, branches and pushes followed); to: statements "
               "before it (with entry: from entry to there); match: text or op containing it, "
               "A|B for either (matched: how many; events: those matching). A statement a goto, branch or push enters "
               "lists them in from. raw: the bytes. An unknown opcode stops the decode (stopped).")

EXPORT_TEXT = {
    'export_labels': ('Exports reflected native UFunction exec thunks (Class::execName) and class default object '
                      'vtables (vtbl_Class) for a module into a labels JSONL file; preserves user names, globals, '
                      'signatures and other builds\' lines. Writes only the local file, never the target.'),
    'export_layout': ('Exports Unreal classes, structs, their own reflected fields (sorted by offset) and enums '
                      'into a layout JSONL file for IDA (import_layouts); closure follows super chains and '
                      'referenced types N steps (capped at 1024 types). Writes only the local file, never the target.'),
    'sdk_dump': ('Walks every loaded Unreal class, script struct and enum (own fields, each class\'s own functions '
                 'with their parameters, enum values) into this '
                 "build's SDK file (<home>/sdk/<exe>-<timestamp>-<size>.jsonl, the layout rows plus path), merged "
                 'with the rows already there (or a fresh, unmerged file at `file`), plus one globals row (GObjects, GNames, GWorld, GEngine, ProcessEvent as '
                 'RVAs, and EngineVersion); '
                 'needs a game-thread tick. Returns the file, counts, unreadable owners and the globals. Writes '
                 'only the local file, never the target.'),
    'assets_export': ('Writes each live object of the classes (and subclasses; no Default__ or archetypes) to '
                      'its own JSON file, <home>/assets/<build key>/<Class>/<path>.json (non-zero reflected values, '
                      "a DataTable's or CurveTable's rows; nested object refs left out so builds compare; names: raw to readable "
                      'when the host\'s names are on), with index.json; a class asked again replaces its folder. '
                      'match: names holding it; at most max (2000) objects a call. Returns dir, counts per class, '
                      'skipped classes and failed objects with why (a class with no objects: why, as its why), never '
                      'the data. Writes only local files.'),
}


def export_schemas() -> dict:
    common = {'timeout': {'type': 'number', 'exclusiveMinimum': 0},
              'max_chars': {'type': 'integer', 'minimum': 0}}
    return {
        'export_labels': (EXPORT_TEXT['export_labels'], {
            'type': 'object', 'additionalProperties': False, 'required': ['file'],
            'properties': {
                'file': {'type': 'string', 'description': 'Destination labels JSONL file (merged in place).'},
                'module': {'type': 'string', 'description': 'Module name (default: main module).'},
                'kinds': {'type': 'array', 'items': {'type': 'string'},
                          'description': 'Kinds to derive: ["exec", "vtable"] (default: both).'},
                **common,
            },
        }),
        'export_layout': (EXPORT_TEXT['export_layout'], {
            'type': 'object', 'additionalProperties': False, 'required': ['file', 'types'],
            'properties': {
                'file': {'type': 'string', 'description': 'Destination layout JSONL file.'},
                'types': {'type': 'array', 'items': {'type': 'string'},
                          'description': 'Class, struct or enum names to export.'},
                'closure': {'type': 'integer', 'minimum': 0,
                            'description': 'Follow super chains and field references N steps (0: super chains only).'},
                **common,
            },
        }),
        'assets_export': (EXPORT_TEXT['assets_export'], {
            'type': 'object', 'additionalProperties': False, 'required': ['classes'],
            'properties': {
                'classes': {'type': 'array', 'items': {'type': 'string'},
                            'description': 'Class names (or path names); subclasses count.'},
                'match': {'type': 'string', 'description': 'Only objects whose name holds it (any case).'},
                'max': {'type': 'integer', 'minimum': 1, 'maximum': 2000,
                        'description': 'Objects this call writes at most (2000).'},
                **common,
            },
        }),
        'sdk_dump': (EXPORT_TEXT['sdk_dump'], {
            'type': 'object', 'additionalProperties': False,
            'properties': {'timeout': {'type': 'number', 'exclusiveMinimum': 0,
                                       'description': 'Seconds per page of the walk (default 120).'},
                           'functions': {'type': 'boolean',
                                         'description': "Each class's own functions and parameters (default true)."},
                           'file': {'type': 'string',
                                    'description': ("Write here instead (relative to the server's folder): a "
                                                    'fresh file from this walk alone, never merged; the '
                                                    "build's own SDK file is left as it is.")},
                           'max_chars': {'type': 'integer', 'minimum': 0}},
        }),
    }


BYTECODE_MORE = 'narrow it with match (statements holding a text), entry (one event) or to'
CALLS = frozenset({kismet.ex.FinalFunction, kismet.ex.LocalFinalFunction, kismet.ex.CallMath,
                   kismet.ex.CallMulticastDelegate})


async def bytecode(tools: Tools, object, function: str | None = None, *, raw: bool = False, entry: int | None = None,
                 to: int | None = None, match: str | None = None, timeout: float | None = None,
                 max_chars: int | None = None) -> Answer:
    """A Blueprint function's bytecode as statements: {function, ref, size, statements [{offset, op, text,
    from?}], stopped?, events?, functions?, matched?}. object is the function (a ref, its text, an address or a
    name), or an object or class with `function` its name (Owner:Name picks one). raw: the bytes, undecoded.
    entry: one event, the statements reachable from that offset (gotos, branches and pushes followed); to:
    statements before it (with entry: from entry to there, in order). A statement a goto, branch or push of the
    script enters lists their offsets in from. An uber graph read whole lists its events. match: statements
    whose text or op contains it, any case, alternatives split by | (events: only those whose name matches);
    matched says how many of how many. Decoded here, so no session keeps the value: a cut one's digest points
    at match, entry and to."""
    def answer(outcome):
        return tools.answer('bytecode', outcome, session=None, kept=False, max_chars=max_chars, more=BYTECODE_MORE)

    for name, given in (('entry', entry), ('to', to)):
        if given is not None and given < 0:
            return answer(Outcome(failed(0, 'runtime', f'bytecode: {name} must be at least 0, got {given}'), 0, None))
    first = await tools.client.run(file=BYTECODE_SCRIPT,
                                   args=convert_args([object, function]) + [not raw, not raw and entry is None],
                                   timeout=timeout)
    found = first.envelope.get('value')
    if not first.ok or not isinstance(found, dict):
        return answer(first)
    code = bytes(found.get('code') or b'')
    owner = found.get('owner')
    head = {'function': f'{owner}:{found.get("name")}' if owner else found.get('name'), 'ref': found.get('fn'),
            'size': len(code)}
    if raw:
        return answer(_joined(first, first, {**head, 'code': code}))
    if not code:
        return answer(_joined(first, first, {**head, 'statements': [],
                                             'stopped': 'no bytecode (a native function)'}))
    wide = {24: True, 12: False}.get(found.get('vector_size'))
    unchecked = None
    whole = kismet.decode(code, 0, False, wide)
    sources: dict[int, list[int]] = {}   # a statement's offset -> the gotos, branches and pushes entering it
    for statement in whole.statements:
        if statement.op in (kismet.ex.Jump, kismet.ex.JumpIfNot, kismet.ex.PushExecutionFlow):
            sources.setdefault(statement.target, []).append(statement.offset)
    if entry is not None and entry < len(code):
        # A mid-statement offset would read operand bytes as opcodes: entry must start a statement of the whole script.
        starts = sorted(s.offset for s in whole.statements)
        if entry in starts:
            pass
        elif whole.stopped:
            unchecked = (f'entry +0x{entry:x} could not be checked as a statement start: the whole script stops '
                         f'early ({whole.stopped})')
        else:
            near = [f'+0x{at:x}' for at in ([max((at for at in starts if at < entry), default=None),
                                             min((at for at in starts if at > entry), default=None)]) if at is not None]
            return answer(Outcome(failed(0, 'runtime', f'bytecode: entry +0x{entry:x} is not a statement start'
                                                       + (f'; nearest: {", ".join(near)}' if near else '')), 0, None))
    decoded = kismet.decode(code, entry or 0, entry is not None and to is None, wide)
    statements = [s for s in decoded.statements if to is None or s.offset < to]
    operands = kismet.Operands()
    for statement in statements:
        kismet.collect(statement, operands)
    objects, properties = sorted(operands.objects), sorted(operands.properties)
    names = sorted(index for index in operands.names if index > 0)
    second = await tools.client.run(file=NAMES_SCRIPT, args=[found.get('fn'), objects, properties, names],
                                    timeout=timeout)
    resolved = second.envelope.get('value')
    if not second.ok or not isinstance(resolved, dict):
        return answer(second)
    symbols, refs = _symbols(resolved, objects, properties, names)
    value = dict(head)
    wants = [part for part in match.lower().split('|') if part] if match else []

    def matches(*texts: str) -> bool:
        return not wants or any(want in text.lower() for want in wants for text in texts)
    rows, calls = [], {}
    for statement in statements:
        op, text = kismet.op_name(statement.op), kismet.render(statement, symbols)
        if not matches(text, op):
            continue
        row = {'offset': kismet.target(statement.offset), 'op': op, 'text': text}
        if statement.offset in sources:
            row['from'] = [kismet.target(at) for at in sources[statement.offset]]
        rows.append(row)
        _calls(statement, symbols, refs, calls)
    value['statements'] = rows
    if wants:
        value['matched'] = f'{len(rows)} of {len(statements)} statements'
    if decoded.stopped:
        value['stopped'] = decoded.stopped
    if calls:
        value['functions'] = list(calls.values())
    if found.get('others') is not None:
        events = []
        for other in found['others']:
            offsets = []
            for statement in kismet.decode(bytes(other.get('code') or b''), wide=wide).statements:
                kismet.entries(statement, found.get('address'), offsets)
            events += [(offset, other.get('name')) for offset in offsets]
        shown = [{'offset': kismet.target(offset), 'function': name}
                 for offset, name in sorted(events, key=lambda event: event[0]) if matches(str(name))]
        if shown or not wants:
            value['events'] = shown
    elif found.get('events_note'):
        value['note'] = found['events_note']
    if unchecked:
        value['note'] = f'{value["note"]}; {unchecked}' if value.get('note') else unchecked
    return answer(_joined(first, second, value))


async def export_labels(tools: Tools, file: str, *, module=None, kinds=('exec', 'vtable'),
                        timeout: float | None = None, max_chars: int | None = None) -> Answer:
    """Export reflected labels (`exec`, `vtable`) for one module into a labels JSONL file."""
    started = time.monotonic()
    try:
        value = await export.export_labels(tools.client, file, module=module, kinds=kinds,
                                           timeout=export.DEFAULT_LABELS_TIMEOUT if timeout is None else timeout)
        envelope = {'ok': True, 'value': value}
    except CallFailed as error:
        envelope = failed(0, error.kind, error.message)
    return tools.local_answer('export_labels', envelope, started, max_chars=max_chars)


async def export_layout(tools: Tools, file: str, types, *, closure: int | None = None,
                        timeout: float | None = None, max_chars: int | None = None) -> Answer:
    """Export Unreal classes, structs, own fields and enums into a layout JSONL file."""
    started = time.monotonic()
    try:
        value = await export.export_layout(tools.client, file, types, closure=closure,
                                           timeout=export.DEFAULT_LAYOUT_TIMEOUT if timeout is None else timeout)
        envelope = {'ok': True, 'value': value}
    except CallFailed as error:
        envelope = failed(0, error.kind, error.message)
    return tools.local_answer('export_layout', envelope, started, max_chars=max_chars)


async def sdk_dump(tools: Tools, *, timeout: float | None = None, functions: bool | None = None,
                   file: str | None = None, max_chars: int | None = None) -> Answer:
    """Walk every loaded class, struct and enum into this build's SDK file, merged with what it holds, or
    into `file`, written fresh."""
    started = time.monotonic()
    host = tools.names
    try:
        value = await export.dump_sdk(
            tools.client, timeout=export.DEFAULT_SDK_TIMEOUT if timeout is None else timeout,
            functions=export.SDK_FUNCTIONS if functions is None else functions,
            names=(lambda row: export.readable_row(host, row)) if host is not None else None, file=file or None)
        envelope = {'ok': True, 'value': value}
    except CallFailed as error:
        envelope = failed(0, error.kind, error.message)
    return tools.local_answer('sdk_dump', envelope, started, max_chars=max_chars)


async def assets_export(tools: Tools, classes, *, match: str | None = None, max: int | None = None,
                        timeout: float | None = None, max_chars: int | None = None) -> Answer:
    """Each live object of the classes to its own JSON file under <home>/assets/<build key>/ (assets.py): a
    summary back, never the data."""
    started = time.monotonic()
    try:
        value = await assets.export_assets(tools.client, classes, match=match, max=max or assets.MAX_OBJECTS,
                                           timeout=assets.DEFAULT_TIMEOUT if timeout is None else timeout,
                                           names=tools.names)
        envelope = {'ok': True, 'value': value}
    except CallFailed as error:
        envelope = failed(0, error.kind, error.message)
    except OSError as error:
        envelope = failed(0, 'runtime', f'assets_export: {error}')
    return tools.local_answer('assets_export', envelope, started, max_chars=max_chars)


def _symbols(resolved: dict, objects: list, properties: list, names: list):
    """The second chunk's answers (arrays in the order asked, false where unresolved) as kismet
    Symbols, and the objects' refs by address."""
    symbols, refs = kismet.Symbols(), {}
    for address, row in zip(objects, resolved.get('objects') or []):
        if isinstance(row, dict):
            symbols.objects[address] = kismet.Object(str(row.get('name', '')), str(row.get('owner') or ''))
            refs[address] = row.get('ref')
    for address, row in zip(properties, resolved.get('properties') or []):
        if isinstance(row, dict) and row.get('name'):
            symbols.properties[address] = kismet.Property(str(row['name']), str(row.get('type') or ''))
    for index, text in zip(names, resolved.get('names') or []):
        if isinstance(text, str):
            symbols.names[index] = text
    return symbols, refs


def _calls(e: kismet.Expr, symbols: kismet.Symbols, refs: dict, out: dict):
    """The functions a statement calls, in order of first use: {name (Owner:Name), ref}."""
    if e.op in CALLS and e.pointer in refs and e.pointer not in out:
        found = symbols.objects[e.pointer]
        out[e.pointer] = {'name': f'{found.owner}:{found.name}' if found.owner else found.name, 'ref': refs[e.pointer]}
    for child in e.children:
        _calls(child, symbols, refs, out)


def _joined(first: Outcome, last: Outcome, value) -> Outcome:
    """One outcome for a verb of two chunk calls: the last envelope carrying `value`, the ticks,
    bytes and time of both."""
    envelope = {**last.envelope, 'value': value}
    joined = Outcome(envelope, last.request_id, last.generation, bytes=last.bytes, duration_ms=last.duration_ms,
                     sources=last.sources, chunk=last.chunk, notices=list(last.notices))
    if first is not last:
        if first.envelope.get('first_tick') is not None:
            envelope['first_tick'] = first.envelope['first_tick']
        envelope['truncated'] = bool(first.envelope.get('truncated') or last.envelope.get('truncated'))
        joined.bytes += first.bytes
        joined.duration_ms += first.duration_ms
        joined.notices = list(first.notices) + [n for n in last.notices if n not in first.notices]
    return joined


def bytecode_schema() -> dict:
    offset = {'anyOf': [{'type': 'integer'}, {'type': 'string'}],
              'description': 'A statement offset: a number or "0x..." text ("+0x..." as bytecode and refs print it).'}
    return {'type': 'object', 'additionalProperties': False, 'required': ['object'],
            'properties': {'object': {'anyOf': [{'type': 'string'}, {'type': 'integer'}, {'type': 'object'}],
                                      'description': REF_TEXT},
                           'function': {'type': 'string'}, 'raw': {'type': 'boolean'}, 'entry': offset, 'to': offset,
                           'match': {'type': 'string'}, 'timeout': {'type': 'number', 'exclusiveMinimum': 0},
                           'max_chars': {'type': 'integer', 'minimum': 0}}}


class Refused(Exception):
    """A tool's arguments refused before any call: the MCP server answers the text as a runtime refusal."""


async def _bytecode(tools: Tools, a: dict) -> Answer:
    for key in ('entry', 'to'):
        if key in a:   # "+0x10" as bytecode prints an offset reads as "0x10"
            given = a[key]
            value = _number(given.strip().removeprefix('+') if isinstance(given, str) else given)
            if value is None:
                raise Refused(f'{key} must be a number or "0x..." text, not {given!r}')
            if value < 0:
                raise Refused(f'{key} must be at least 0, not {value}')
            a[key] = value
    return await bytecode(tools, a['object'], a.get('function'), raw=a.get('raw', False), entry=a.get('entry'),
                          to=a.get('to'), match=a.get('match'), timeout=a.get('timeout'),
                          max_chars=a.get('max_chars'))


CALLS_OF = {
    'bytecode': _bytecode,
    'export_labels': lambda tools, a: export_labels(
        tools, a['file'], module=a.get('module'), kinds=a.get('kinds', ('exec', 'vtable')), timeout=a.get('timeout'),
        max_chars=a.get('max_chars')),
    'export_layout': lambda tools, a: export_layout(
        tools, a['file'], a['types'], closure=a.get('closure'), timeout=a.get('timeout'),
        max_chars=a.get('max_chars')),
    'assets_export': lambda tools, a: assets_export(
        tools, a['classes'], match=a.get('match'), max=a.get('max'), timeout=a.get('timeout'),
        max_chars=a.get('max_chars')),
    'sdk_dump': lambda tools, a: sdk_dump(
        tools, timeout=a.get('timeout'), functions=a.get('functions'), file=a.get('file'),
        max_chars=a.get('max_chars')),
}


def tools() -> list[tuple[str, str, dict, bool]]:
    """(name, description, schema, writes_files) of each tool here, in listing order."""
    return [('bytecode', BYTECODE_TEXT, bytecode_schema(), False)] + [
        (name, description, schema, True) for name, (description, schema) in export_schemas().items()]


# The argument keys whose arrays hold text only (the MCP server checks each item).
STRING_LISTS = frozenset({'kinds', 'types', 'classes'})
