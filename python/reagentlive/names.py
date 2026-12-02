"""A host's names: readable names for obfuscated reflected names, native members reflection does not list,
and the labels files whose confirmed names annotate the code tools. All three come from the host's
`reagentlive.json` (the `--project` folder's, or the nearest one above it), under one switch:

    "names": {"enabled": true, "map": "names.json", "native": "native-members.txt", "labels": ["labels.jsonl"]}

Paths are relative to that file. `enabled` false (a blind test) exposes none of them anywhere.

The names map is a neutral file the host produces; ReAgentLive knows nothing of how names were hidden:

    {"names": {"<raw>": "<Readable>" | {"name", "owner"?, "type"?, "size"?} | [{...}, ...]}}

A plain string names the raw token wherever it appears. An entry with an owner (the declaring struct's
name, raw or readable), a property type or a size names only a member matching them, so a stale file never
mislabels a moved field; where a value carries no owner, type or size (a map key) it keeps the raw name.

Where names apply: here, in the client. Results are renamed after they arrive (rows' `name` with `raw`
beside it; map keys and other text under the document's `names`, readable to raw). A call carries, ahead of
its own Lua (the prelude), only the entries whose readable names its chunk, files and args mention, plus
the native members file; the library resolves path steps, fields, functions and classes through them
(lua/lib/ue/names.lua). The whole map never enters the target.

The native members file is the host's, one member per line, `#` comments:

    <Owner> <offset> <type>[n] <Name> <timestamp>

type as a typed layout's (native.layout), a trailing `?` on Name for an unconfirmed name, timestamp the
process image's PE timestamp when it was labelled (hex). A later line for the same owner and offset
replaces an earlier one. `native_member` appends one.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from .printers import ref_text

CONFIG = 'reagentlive.json'
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
PRELUDE_ROWS = 4096          # alias rows one call carries, at most
PARTIAL_ROWS = 128           # rows one partial word adds, at most (field_find's text matches readable names)
PARTIAL_MIN = 4              # the shortest word matched inside readable names
LITERAL = re.compile(r"\"([^\"\\\n]*)\"|'([^'\\\n]*)'")   # a Lua string literal's text, one line
PRELUDE_CACHE = 64
ROW_NAME_KEYS = ('name', 'field')
MEMBER_LINE = re.compile(r'^(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)$')


class NamesError(Exception):
    pass


@dataclass(frozen=True)
class Entry:
    name: str
    owner: str | None = None
    type: str | None = None
    size: int | None = None

    @property
    def plain(self) -> bool:
        return self.owner is None and self.type is None and self.size is None


def bare(name: str) -> str:
    """A readable name as paths match it: any case, the trailing '?' optional."""
    name = name.lower()
    return name[:-1] if name.endswith('?') else name


def _entry(raw: str, value, path: str) -> Entry:
    if isinstance(value, str) and value:
        return Entry(value)
    if isinstance(value, dict) and isinstance(value.get('name'), str) and value['name']:
        extra = set(value) - {'name', 'owner', 'type', 'size'}
        size = value.get('size')
        if extra or not isinstance(value.get('owner', ''), str) or not isinstance(value.get('type', ''), str) or \
                (size is not None and (isinstance(size, bool) or not isinstance(size, int) or size < 0)):
            raise NamesError(f'{path}: {raw}: an entry is {{name, owner?, type?, size?}} (owner and type text, '
                             'size an integer)')
        return Entry(value['name'], value.get('owner') or None, value.get('type') or None, size)
    raise NamesError(f'{path}: {raw}: a readable name, {{name, owner?, type?, size?}} or a list of them')


class NameMap:
    """The names map, read again when the file changes."""

    def __init__(self, path: str):
        self.path = path
        self.stamp = None
        self.raw: dict[str, list[Entry]] = {}
        self.readable: dict[str, list[tuple[str, Entry]]] = {}
        self.error: str | None = None
        self.version = 0

    def fresh(self):
        try:
            info = os.stat(self.path)
            stamp = (info.st_mtime_ns, info.st_size)
        except OSError:
            stamp = None
        if stamp == self.stamp:
            return
        self.stamp, self.version = stamp, self.version + 1
        self.raw, self.readable, self.error = {}, {}, None
        if stamp is None:
            self.error = f'{self.path}: missing'
            return
        try:
            with open(self.path, encoding='utf-8') as handle:
                document = json.load(handle)
            names = document.get('names') if isinstance(document, dict) else None
            if not isinstance(names, dict):
                raise NamesError(f'{self.path}: expected {{"names": {{raw: readable, ...}}}}')
            for raw, value in names.items():
                entries = [_entry(raw, item, self.path) for item in (value if isinstance(value, list) else [value])]
                self.raw[raw] = entries
                for entry in entries:
                    self.readable.setdefault(bare(entry.name), []).append((raw, entry))
        except (OSError, ValueError, NamesError) as error:
            self.raw, self.readable = {}, {}
            self.error = str(error)

    def plain(self, raw: str) -> str | None:
        """The readable name of a raw token that names it everywhere, or None."""
        for entry in self.raw.get(raw, ()):
            if entry.plain:
                return entry.name
        return None

    def owner_matches(self, wanted: str, owner) -> bool:
        return isinstance(owner, str) and (owner == wanted or self.plain(owner) == wanted)

    def for_row(self, raw: str, owner=None, kind=None, size=None) -> str | None:
        """The readable name of a row's raw name: a plain entry, or one whose owner, type and size match."""
        for entry in self.raw.get(raw, ()):
            if entry.owner is not None and not self.owner_matches(entry.owner, owner):
                continue
            if entry.type is not None and entry.type != kind:
                continue
            if entry.size is not None and (isinstance(size, bool) or entry.size != size):
                continue
            return entry.name
        return None

    def containing(self, word: str) -> list[str]:
        """The readable names (as `bare` keys) holding word (a `bare` key), at most PARTIAL_ROWS; kept per map
        version."""
        cache = getattr(self, '_containing', None)
        if cache is None or cache[0] != self.version:
            cache = self._containing = (self.version, {})
        found = cache[1].get(word)
        if found is None:
            found = []
            for key in self.readable:
                if word in key and key != word:
                    found.append(key)
                    if len(found) >= PARTIAL_ROWS:
                        break
            cache[1][word] = found
        return found

    def owners(self, owner: str) -> list[str]:
        """An entry's owner and the raw names it stands for."""
        out = [owner]
        out += [raw for raw, entry in self.readable.get(bare(owner), ()) if entry.plain and raw not in out]
        return out


@dataclass
class Member:
    owner: str
    offset: int
    type: str
    name: str
    timestamp: int
    line: int


class NativeFile:
    """The host's native members file: read again when it changes; `append` adds a line."""

    def __init__(self, path: str):
        self.path = path
        self.stamp = None
        self.members: list[Member] = []
        self.bad: list[str] = []
        self.version = 0

    def fresh(self):
        try:
            info = os.stat(self.path)
            stamp = (info.st_mtime_ns, info.st_size)
        except OSError:
            stamp = None
        if stamp == self.stamp:
            return
        self.stamp, self.version = stamp, self.version + 1
        self.members, self.bad = [], []
        if stamp is None:
            return
        try:
            with open(self.path, encoding='utf-8') as handle:
                lines = handle.read().splitlines()
        except (OSError, UnicodeDecodeError) as error:
            self.bad.append(f'{self.path}: {error}')
            return
        for number, line in enumerate(lines, 1):
            text = line.split('#', 1)[0].strip()
            if not text:
                continue
            found = MEMBER_LINE.match(text)
            try:
                if not found:
                    raise ValueError
                owner, offset, kind, name, stamp_text = found.groups()
                self.members.append(Member(owner, int(offset, 0), kind, name, int(stamp_text, 16), number))
            except ValueError:
                self.bad.append(f'line {number}: expected <Owner> <offset> <type>[n] <Name> <timestamp>')

    def append(self, owner: str, offset: int, kind: str, name: str, timestamp: int) -> str:
        line = f'{owner} {offset:#x} {kind} {name} {timestamp:08x}'
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        ending = ''
        try:
            with open(self.path, 'rb') as handle:
                handle.seek(0, os.SEEK_END)
                if handle.tell():
                    handle.seek(-1, os.SEEK_END)
                    ending = '' if handle.read(1) == b'\n' else '\n'
        except OSError:
            pass
        with open(self.path, 'a', encoding='utf-8', newline='\n') as handle:
            handle.write(ending + line + '\n')
        return line


def lua_text(value: str) -> str:
    """A Lua string literal for any text."""
    out = ['"']
    for byte in value.encode('utf-8'):
        if byte in (0x22, 0x5c) or byte < 0x20 or byte >= 0x7f:
            out.append(f'\\{byte:03d}')
        else:
            out.append(chr(byte))
    return ''.join(out) + '"'


def _lua_value(value) -> str:
    if value is None or value is False:
        return 'false'
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return lua_text(value)
    return '{' + ','.join(_lua_value(item) for item in value) + '}'


def partial_words(texts) -> set[str]:
    """Words a text filter may match inside readable names: the identifiers in a chunk's or file's string
    literals and in plain text arguments, PARTIAL_MIN long or more, when some text calls field_find (whose
    text filter matches part of a name); else none."""
    if not any(isinstance(text, str) and 'field_find' in text for text in texts):
        return set()
    out: set[str] = set()
    for text in texts:
        if not isinstance(text, str):
            continue
        pieces = [a or b for a, b in LITERAL.findall(text)] if ('"' in text or "'" in text) else [text]
        for piece in pieces:
            out.update(bare(word) for word in IDENTIFIER.findall(piece) if len(word) >= PARTIAL_MIN)
    return out


def mentioned(texts) -> set[str]:
    """Every identifier in the texts (and in the strings of lists and maps among them), as `bare` keys."""
    out: set[str] = set()

    def walk(value, depth=0):
        if isinstance(value, str):
            out.update(bare(word) for word in IDENTIFIER.findall(value))
        elif depth < 16 and isinstance(value, (list, tuple)):
            for item in value:
                walk(item, depth + 1)
        elif depth < 16 and isinstance(value, dict):
            for key, item in value.items():
                walk(key, depth + 1)
                walk(item, depth + 1)
    walk(list(texts))
    return out


@dataclass
class HostNames:
    """The host's names config (enabled): the map, the native members file and the labels files."""
    config: str
    map: NameMap | None = None
    native: NativeFile | None = None
    labels: list[str] = field(default_factory=list)
    _preludes: dict = field(default_factory=dict)

    # The prelude: what a call carries ahead of its own Lua.
    def prelude(self, texts) -> str | None:
        rows = []
        if self.map is not None:
            self.map.fresh()
            if self.map.readable:
                words = mentioned(texts)
                if self.native is not None:
                    self.native.fresh()
                    words |= {bare(m.owner) for m in self.native.members}
                for word in sorted(partial_words(texts)):
                    words.update(self.map.containing(word))
                for word in sorted(words):
                    for raw, entry in self.map.readable.get(word, ()):
                        owners = tuple(self.map.owners(entry.owner)) if entry.owner else None
                        rows.append((entry.name, raw, owners, entry.type, entry.size))
                        if len(rows) >= PRELUDE_ROWS:
                            break
        members = None
        if self.native is not None:
            self.native.fresh()
            members = [(m.owner, m.offset, m.type, m.name, m.timestamp, m.line) for m in self.native.members]
        if not rows and members is None:
            return None
        key = (tuple(rows), tuple(members or ()))
        text = self._preludes.get(key)
        if text is None:
            parts = ['local P = unreal and unreal._', 'if not P or not P.names_add then return end']
            if rows:
                parts.append('P.names_add' + _lua_value(rows))
            if members is not None:
                parts.append('P.natives_set' + _lua_value(members))
            text = '\n'.join(parts) + '\n'
            if len(self._preludes) >= PRELUDE_CACHE:
                self._preludes.clear()
            self._preludes[key] = text
        return text

    # Results
    def rename(self, value):
        """A result with readable names: (value, {readable: raw} for every name renamed outside a row's own)."""
        if self.map is None:
            return value, {}
        self.map.fresh()
        if not self.map.raw:
            return value, {}
        names: dict[str, str] = {}
        known = self.map

        def walk(item, depth):
            if depth > 64:
                return item
            if isinstance(item, str):
                readable = known.plain(item)
                if readable is None:
                    return item
                names[readable] = item
                return readable
            if isinstance(item, list):
                return [walk(element, depth + 1) for element in item]
            if not isinstance(item, dict) or ref_text(item) is not None:
                return item
            out = {}
            for key, element in item.items():
                if key in ROW_NAME_KEYS and isinstance(element, str) and 'raw' not in item:
                    readable = known.for_row(element, item.get('owner'), item.get('type'), item.get('size'))
                    if readable is not None:
                        out[key], out['raw'] = readable, element
                        continue
                shown = walk(element, depth + 1)
                if isinstance(key, str):
                    readable = known.plain(key)
                    if readable is not None and readable not in item and readable not in out:
                        names[readable] = key
                        out[readable] = shown
                        continue
                out[key] = shown
            return out
        return walk(value, 0), names

    def readable_names(self, value) -> dict[str, str]:
        """{raw: readable} for every key and text in value that the map names everywhere (a plain entry): what
        a file of raw values carries beside them (assets_export)."""
        if self.map is None:
            return {}
        self.map.fresh()
        if not self.map.raw:
            return {}
        out: dict[str, str] = {}
        known = self.map

        def walk(item, depth):
            if depth > 64:
                return
            if isinstance(item, str):
                readable = known.plain(item)
                if readable is not None:
                    out[item] = readable
            elif isinstance(item, list):
                for element in item:
                    walk(element, depth + 1)
            elif isinstance(item, dict):
                for key, element in item.items():
                    walk(key, depth + 1)
                    walk(element, depth + 1)
        walk(value, 0)
        return out

    def sdk_row(self, row: dict) -> dict:
        """An SDK file row with `readable` beside its own name (and each param's), or none of them."""
        row.pop('readable', None)
        for param in row.get('params') or []:
            if isinstance(param, dict):
                param.pop('readable', None)
        if self.map is None:
            return row
        self.map.fresh()
        key = 'field' if row.get('kind') == 'field' else 'name'
        if isinstance(row.get(key), str):
            readable = self.map.for_row(row[key], row.get('owner'), row.get('type'), row.get('size'))
            if readable is not None:
                row['readable'] = readable
        if row.get('kind') == 'function':
            for param in row.get('params') or []:
                if isinstance(param, dict) and isinstance(param.get('name'), str):
                    readable = self.map.for_row(param['name'], row.get('name'), param.get('type'), param.get('size'))
                    if readable is not None:
                        param['readable'] = readable
        return row

    def status(self) -> dict:
        out = {'config': self.config}
        if self.map is not None:
            self.map.fresh()
            out['map'] = {'path': self.map.path, 'entries': len(self.map.raw)}
            if self.map.error:
                out['map']['error'] = self.map.error
        if self.native is not None:
            self.native.fresh()
            out['native'] = {'path': self.native.path, 'members': len(self.native.members)}
            if self.native.bad:
                out['native']['bad_lines'] = self.native.bad[:16]
        if self.labels:
            out['labels'] = list(self.labels)
        return out


def find_config(folder: str) -> str | None:
    """The host config: `reagentlive.json` in folder or the nearest folder above it."""
    folder = os.path.abspath(folder)
    while True:
        path = os.path.join(folder, CONFIG)
        if os.path.isfile(path):
            return path
        up = os.path.dirname(folder)
        if up == folder:
            return None
        folder = up


def load(folder: str) -> HostNames | None:
    """The host's names from its config, or None when it has none or turns them off. Raises NamesError for a
    malformed `names` section, so a broken host fails at start."""
    path = find_config(folder)
    if path is None:
        return None
    try:
        with open(path, encoding='utf-8') as handle:
            document = json.load(handle)
    except (OSError, ValueError) as error:
        raise NamesError(f'{path}: {error}') from None
    section = document.get('names') if isinstance(document, dict) else None
    if section is None:
        return None
    if not isinstance(section, dict) or not isinstance(section.get('enabled'), bool) or \
            set(section) - {'enabled', 'map', 'native', 'labels'}:
        raise NamesError(f'{path}: names is {{"enabled": true|false, "map"?, "native"?, "labels"?}}')
    if not section['enabled']:
        return None
    root = os.path.dirname(path)

    def file(value, key):
        if not isinstance(value, str) or not value:
            raise NamesError(f'{path}: names.{key} is a path')
        return os.path.normpath(os.path.join(root, value))
    labels = section.get('labels') or []
    if isinstance(labels, str):
        labels = [labels]
    if not isinstance(labels, list):
        raise NamesError(f'{path}: names.labels is a path or a list of them')
    return HostNames(path,
                     NameMap(file(section['map'], 'map')) if 'map' in section else None,
                     NativeFile(file(section['native'], 'native')) if 'native' in section else None,
                     [file(item, 'labels') for item in labels])


__all__ = ['CONFIG', 'Entry', 'HostNames', 'Member', 'NameMap', 'NamesError', 'NativeFile', 'bare', 'find_config',
           'load', 'lua_text', 'mentioned']
