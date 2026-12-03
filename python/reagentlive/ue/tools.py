"""The Unreal MCP tools: the typed reads (find, get, each, read, peek, script), the exports (export_labels,
export_layout, assets_export, sdk_dump), native_member and game_thread, each an engines.Tool over a verb in
verbs.py. Ranks place them among the core's tools (engines.py).
"""
from __future__ import annotations

from ..code.verbs import _number
from ..engines import Refused, Tool
from . import verbs

REF_TEXT = ('An object: a ref as results print it ("ue:Class@0x7ff6...#12"), an address ("0x..."), an '
            'exact object name, or a path name ("/Script/Pkg.Default__Class", the path the SDK dump writes).')
FIND_TEXT = ('Unreal objects by name text (any case) and/or class (the class or a parent): {rows: [{ref, name, '
             'class, outer}], more, note?}, at most max (200) rows, more true when there were more. exact: the '
             'whole name, case sensitive. name, class and outer also take a path name ("/Script/Pkg.Name"). live: '
             'no Default__ or archetype objects. A whole-table walk spans ticks. In a chunk unreal.find{...} returns '
             'the rows list first, then more and note (local rows, more, note = unreal.find{...}).')
GET_TEXT = ("An Unreal object's reflected values: every field, one path (\"Health\", \"Stats.Armor\", "
            "\"Items[2].Count\"; object pointers are followed), or a list of paths. Arrays, sets and maps show "
            "their first elements (16; elements raises it) with count and truncated; nonzero leaves out zero fields. "
            "A Function object with no paths gives its flags, exec (RVA), parms_size and params (out or ret marked). "
            "A DataTable's rows are no field: its RowMap shows their count (a CurveTable's: its first curves with "
            "their keys); unreal.rows in lua_read reads them. "
            "Paths step into an InstancedStruct's payload (Items[2].value.Field). A null object pointer reads as "
            "false (nonzero leaves it out); a weak pointer to a freed object as {index, serial, gone}.")
EACH_TEXT = ("One row per live instance of an Unreal class (or a subclass) with the chosen fields' values: "
             "{rows: [{ref, name, <path>: value}], more, note?, failed?}; a path that fails gives {error}, or, when "
             "it failed the same way on every row, leaves the rows and failed {path: error} names it once. A null "
             "object pointer reads as false; a weak pointer to a freed object as {index, serial, gone}.")
SCRIPT_TEXT = ("A Blueprint function's bytecode as statements with offsets, its operands named (properties, "
               "functions with their owner, names); an uber graph read whole adds the events entering it. object: "
               "the function, or an object or class with function its name (Owner:Name picks one). entry: one event "
               "(a statement start), the statements reachable from that offset (gotos, branches and pushes followed); to: statements "
               "before it (with entry: from entry to there); match: text or op containing it, "
               "A|B for either (matched: how many; events: those matching). A statement a goto, branch or push enters "
               "lists them in from. raw: the bytes. An unknown opcode stops the decode (stopped).")
READ_TEXT = ('Raw bytes: n (64) at an address, or of an object at offset (its ref checked first), as hex; or layout, '
             'a typed layout ("u8 phase, pad 3, f32 duration, f64[3] start": types i8 u8 i16 u16 i32 u32 i64 u64 '
             'f32 f64 ptr, [n] counts, optional names, pad n gaps) decoded into {name: value} (an unnamed field '
             'under "+0x<offset>"), its size read.')
PEEK_TEXT = ('What n (8, at most 64) qwords at an address (or an object\'s, at offset) hold, a row each {address, '
             'offset, kind}: object (a live object: ref, name, class), module (ptr, module, rva, section, code: '
             'code or data; label where the host\'s checked labels name it), heap (region: type, protect; kind '
             'mapped or image for such memory), value (hex, i32/f32 pairs, f64, name_hint: a pooled name its low '
             'half indexes, only a hint) or unreadable. Each new heap region costs a tick (regions false: none); '
             'owner gives each heap row the object holding it (one object table walk).')
NATIVE_MEMBER_TEXT = ("Names state reflection does not list (inside padding) for good: appends <owner> <offset> <type> "
                      "<name> to the host's native members file, after checking it against the object's class "
                      'chain (refused when it overlaps a reflected field or ends past the class size). type is one '
                      'typed-layout field ("f64[3]"), name a trailing "?" when unconfirmed. get and unreal.fields then '
                      'show it as {native: true, ...} on that class; a later line for the same owner and offset '
                      'replaces it; stale: labelled under another build. Writes only the local file, never the target.')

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


GAME_THREAD_TEXT = ('Inspect, check, arm or disarm the Unreal game-thread Draw hook (needed for ue.* / find / get / '
                    'each / script on standalone Unreal DLLs). action="state" reads state; "find" checks the viewport '
                    'Draw vtable slot without writing; "arm" swaps one vtable pointer in a private copy (arm only as the '
                    'host notes allow, else ask the user first; never pass force=true unless the user explicitly '
                    'overrides a failed check); "off" restores '
                    'the table. Available in --read-only mode without exposing lua_write.')


def typed_schemas() -> dict:
    common = {'session': {'type': 'string', 'description': 'Keeps globals and `last` between calls.'},
              'timeout': {'type': 'number', 'exclusiveMinimum': 0},
              'max_chars': {'type': 'integer', 'minimum': 0}}
    ref = {'anyOf': [{'type': 'string'}, {'type': 'integer'}, {'type': 'object'}], 'description': REF_TEXT}

    def schema(properties: dict, required: list, session: bool = True) -> dict:
        kept = common if session else {key: item for key, item in common.items() if key != 'session'}
        return {'type': 'object', 'additionalProperties': False, 'required': required,
                'properties': {**properties, **kept}}
    paths = {'anyOf': [{'type': 'string'}, {'type': 'array', 'items': {'type': 'string'}}]}
    number = {'anyOf': [{'type': 'integer'}, {'type': 'string'}], 'description': 'A number or "0x..." text.'}
    offset = {'anyOf': [{'type': 'integer'}, {'type': 'string'}],
              'description': 'A statement offset: a number or "0x..." text ("+0x..." as script and refs print it).'}
    return {
        'find': (FIND_TEXT, schema({'name': {'type': 'string'}, 'class': {'type': 'string'}, 'outer': ref,
                                    'exact': {'type': 'boolean'}, 'live': {'type': 'boolean'},
                                    'max': {'type': 'integer', 'minimum': 1}}, [])),
        'get': (GET_TEXT, schema({'object': ref, 'paths': paths, 'elements': {'type': 'integer', 'minimum': 1},
                                  'nonzero': {'type': 'boolean'}}, ['object'])),
        'each': (EACH_TEXT, schema({'class': {'type': 'string'}, 'fields': {'type': 'array', 'items': {'type': 'string'}},
                                    'outer': ref, 'live': {'type': 'boolean'},
                                    'max': {'type': 'integer', 'minimum': 1}}, ['class'])),
        'read': (READ_TEXT, schema({'at': ref, 'n': number, 'offset': number, 'layout': {'type': 'string'}},
                                   ['at'])),
        'peek': (PEEK_TEXT, schema({'at': ref, 'n': number, 'offset': number, 'owner': {'type': 'boolean'},
                                    'regions': {'type': 'boolean'}}, ['at'])),
        'script': (SCRIPT_TEXT, schema({'object': ref, 'function': {'type': 'string'}, 'raw': {'type': 'boolean'},
                                        'entry': offset, 'to': offset, 'match': {'type': 'string'}},
                                       ['object'], session=False)),   # decoded here: no session keeps it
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


def game_thread_schema() -> dict:
    return {
        'type': 'object', 'additionalProperties': False,
        'properties': {
            'action': {'type': 'string', 'enum': ['state', 'find', 'arm', 'off'],
                       'description': 'state (default), find (read-only check), arm (hook Draw), or off (restore).'},
            'force': {'type': 'boolean',
                      'description': 'Override a failed entry check on arm (only when explicitly authorized by user).'},
            'wait_ms': {'type': 'integer', 'minimum': 0,
                        'description': 'Milliseconds to wait for find/arm to finish checking (default 2000).'},
            'timeout': {'type': 'number', 'exclusiveMinimum': 0},
        },
    }


def native_member_schema() -> dict:
    return {'type': 'object', 'additionalProperties': False, 'required': ['object', 'offset', 'type', 'name'],
            'properties': {
                'object': {'anyOf': [{'type': 'string'}, {'type': 'integer'}, {'type': 'object'}],
                           'description': REF_TEXT + ' Its class chain decides the owner.'},
                'offset': {'anyOf': [{'type': 'integer'}, {'type': 'string'}],
                           'description': "The member's offset in the object (0x538)."},
                'type': {'type': 'string', 'description': 'One typed-layout field: "f32", "f64[3]", "ptr".'},
                'name': {'type': 'string', 'description': 'Letters, digits and _; a trailing ? marks it unconfirmed.'},
                'timeout': {'type': 'number', 'exclusiveMinimum': 0},
                'max_chars': {'type': 'integer', 'minimum': 0}}}




def _call(arguments: dict) -> dict:
    return {key: arguments[key] for key in ('session', 'timeout', 'max_chars') if key in arguments}


# The typed tools' number arguments (a number or "0x..." text, as the code tools take them): their bounds.
TYPED_NUMBERS = {'read': {'n': (0, None), 'offset': (0, None)}, 'peek': {'n': (1, 64), 'offset': (0, None)},
                 'script': {'entry': (0, None), 'to': (0, None)}}

TYPED = {
    'find': lambda tools, a: verbs.find(tools, name=a.get('name'), cls=a.get('class'), outer=a.get('outer'),
                                        exact=a.get('exact', False), live=a.get('live', False), max=a.get('max'),
                                        **_call(a)),
    'get': lambda tools, a: verbs.get(tools, a['object'], a.get('paths'), elements=a.get('elements'),
                                      nonzero=a.get('nonzero', False), **_call(a)),
    'each': lambda tools, a: verbs.each(tools, cls=a['class'], fields=a.get('fields'), outer=a.get('outer'),
                                        live=a.get('live', True), max=a.get('max'), **_call(a)),
    'read': lambda tools, a: verbs.read(tools, a['at'], a.get('n'), offset=a.get('offset', 0),
                                        layout=a.get('layout'), **_call(a)),
    'peek': lambda tools, a: verbs.peek(tools, a['at'], a.get('n'), offset=a.get('offset', 0),
                                        owner=a.get('owner', False), regions=a.get('regions', True), **_call(a)),
    'script': lambda tools, a: verbs.script(tools, a['object'], a.get('function'), raw=a.get('raw', False),
                                            entry=a.get('entry'), to=a.get('to'), match=a.get('match'),
                                            **_call(a)),
}


def _typed(name: str):
    async def call(tools, arguments: dict):
        for key, (low, high) in TYPED_NUMBERS.get(name, {}).items():
            if key in arguments:
                given = arguments[key]   # "+0x10" as script prints an offset reads as "0x10"
                value = _number(given.strip().removeprefix('+') if isinstance(given, str) else given)
                if value is None:
                    raise Refused(f'{key} must be a number or "0x..." text, not {arguments[key]!r}')
                if value < low:
                    raise Refused(f'{key} must be at least {low}, not {value}')
                if high is not None and value > high:
                    raise Refused(f'{key} must be at most {high}, not {value}')
                arguments[key] = value
        return await TYPED[name](tools, arguments)
    return call


EXPORTS = {
    'export_labels': lambda tools, a: verbs.export_labels(
        tools, a['file'], module=a.get('module'), kinds=a.get('kinds', ('exec', 'vtable')), timeout=a.get('timeout'),
        max_chars=a.get('max_chars')),
    'export_layout': lambda tools, a: verbs.export_layout(
        tools, a['file'], a['types'], closure=a.get('closure'), timeout=a.get('timeout'),
        max_chars=a.get('max_chars')),
    'assets_export': lambda tools, a: verbs.assets_export(
        tools, a['classes'], match=a.get('match'), max=a.get('max'), timeout=a.get('timeout'),
        max_chars=a.get('max_chars')),
    'sdk_dump': lambda tools, a: verbs.sdk_dump(
        tools, timeout=a.get('timeout'), functions=a.get('functions'), file=a.get('file'),
        max_chars=a.get('max_chars')),
}
# Where each export sits among the core's tools: export_labels, export_layout and assets_export before
# ida_workspace (43), sdk_dump after it.
EXPORT_RANKS = {'export_labels': 40, 'export_layout': 41, 'assets_export': 42, 'sdk_dump': 44}


def _tools() -> tuple[Tool, ...]:
    out = [Tool(name, description, schema, _typed(name), rank=10)
           for name, (description, schema) in typed_schemas().items()]
    out += [Tool(name, description, schema, EXPORTS[name], rank=EXPORT_RANKS[name], read_only=False)
            for name, (description, schema) in export_schemas().items()]
    out.append(Tool('native_member', NATIVE_MEMBER_TEXT, native_member_schema(),
                    lambda tools, a: verbs.native_member(tools, a['object'], a['offset'], a['type'], a['name'],
                                                         timeout=a.get('timeout'), max_chars=a.get('max_chars')),
                    rank=60, read_only=False, native=True))
    out.append(Tool('game_thread', GAME_THREAD_TEXT, game_thread_schema(),
                    lambda tools, a: verbs.game_thread(tools, a.get('action', 'state'), force=a.get('force', False),
                                                       wait_ms=a.get('wait_ms', 2000), timeout=a.get('timeout')),
                    rank=80, read_only=False))
    return tuple(out)


# The argument keys whose arrays hold text only (the MCP server checks each item).
STRING_LISTS = frozenset({'fields', 'kinds', 'types', 'classes'})
TOOLS = _tools()
