"""A host's names: display names for raw reflected names, native members reflection does not list, and the
labels files whose confirmed names annotate the code tools. All three come from the host's `reagentlive.json`
(the `--project` folder's, or the nearest one above it), under one switch:

    "names": {"enabled": true, "map": "names.json", "native": "native-members.txt", "labels": ["labels.jsonl"],
              "targets": ["Game"]}

Paths are relative to that file. `targets` (optional): the exe names (without .exe, any case) the names apply
to; other agents get none. Without it, every agent. `enabled` false (a blind test), no `names` section, or an
agent the names do not serve: the client sends and shows none of them. The agent may still hold a names file it
loaded (an earlier run wrote it): every chunk call and every mod a client starts then carries `NAMES_OFF`, which
turns the library's names off in that session (`P.names_use(nil)`), so its results show raw names only. A mod
the agent starts from its folder has no client: it still uses `names.txt` when the file is there (the DLL alone
is the player's product). `targets` reports the agent's `agent_rows` with names off too.

The names map is a neutral file the host produces; ReAgentLive knows nothing of where its names came from:

    {"names": {"<raw>": "<Display>" | {"name", "owner"?, "type"?, "size"?} | [{...}, ...]}}

A plain string names the raw token wherever it appears. An entry with an owner (the declaring struct's
name, raw or display), a property type or a size names only a member matching them, so a stale file never
mislabels a moved field; where a value carries no owner, type or size (a map key) it keeps the raw name.

Where names apply:
- In the target (lua/lib/ue/names.lua): the agent loads `<home>/mods/<exe>/names.txt` (the map's rows, one a
  line: raw<tab>display[<tab>owners<tab>type<tab>size]) into its dict `names` once, at its first session,
  chunk or mod; the library's lookups, comparisons and text searches go through it. `publish` writes that file
  from the map for a game's exe (the server does it for each agent the names serve, and for each listed
  target at start). A changed map reaches a target with a fresh agent (re-inject): the agent never reloads.
- Here, in the client: results are rendered with display names after they arrive (rows' `name` with `raw`
  beside it; map keys and other text under the document's `names`, display to raw), and an error's message
  shows display names for the raw words it holds.

The native members file is the host's, one member per line, `#` comments:

    <Owner> <offset> <type>[n] <Name> <timestamp>

type as a typed layout's (native.layout), a trailing `?` on Name for an unconfirmed name, timestamp the
process image's PE timestamp when it was labelled (hex). A later line for the same owner and offset
replaces an earlier one. `unreal.native_line` checks one and gives its line to append. It goes whole with every
chunk call (`HostNames.prelude`); tick mods do not get it.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field

from . import paths
from .ue.printer import ref_text

CONFIG = 'reagentlive.json'
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
ROW_NAME_KEYS = ('name', 'field')
MEMBER_LINE = re.compile(r'^(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)$')
NAMES_FILE = 'names.txt'   # in <home>/mods/<exe>/: the agent's names (its dict `names`)
# What a session runs after the library when the host's names are off for its agent: no display names in it.
NAMES_OFF = 'local P = unreal and unreal._\nif P and P.names_use then P.names_use(nil) end\n'
CONTROL = re.compile(r'[\x00-\x1f]')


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
    """A display name as lookups match it: any case, the trailing '?' optional."""
    name = name.lower()
    return name[:-1] if name.endswith('?') else name


def _entry(raw: str, value, path: str) -> Entry:
    if isinstance(value, str) and value:
        entry = Entry(value)
    elif isinstance(value, dict) and isinstance(value.get('name'), str) and value['name']:
        extra = set(value) - {'name', 'owner', 'type', 'size'}
        size = value.get('size')
        if extra or not isinstance(value.get('owner', ''), str) or not isinstance(value.get('type', ''), str) or \
                (size is not None and (isinstance(size, bool) or not isinstance(size, int) or size < 0)):
            raise NamesError(f'{path}: {raw}: an entry is {{name, owner?, type?, size?}} (owner and type text, '
                             'size an integer)')
        entry = Entry(value['name'], value.get('owner') or None, value.get('type') or None, size)
    else:
        raise NamesError(f'{path}: {raw}: a display name, {{name, owner?, type?, size?}} or a list of them')
    texts = [raw, entry.name, entry.owner or '', entry.type or '']
    if any(CONTROL.search(text) for text in texts) or any(' ' in text for text in texts[2:]):
        raise NamesError(f'{path}: {raw}: names hold no control characters (owner and type no spaces either)')
    return entry


class NameMap:
    """The names map, read again when the file changes."""

    def __init__(self, path: str):
        self.path = path
        self.stamp = None
        self.raw: dict[str, list[Entry]] = {}
        self.display: dict[str, list[tuple[str, Entry]]] = {}
        self.error: str | None = None
        self.version = 0
        self._text: tuple[int, str] | None = None

    def fresh(self):
        try:
            info = os.stat(self.path)
            stamp = (info.st_mtime_ns, info.st_size)
        except OSError:
            stamp = None
        if stamp == self.stamp:
            return
        self.stamp, self.version = stamp, self.version + 1
        self.raw, self.display, self.error = {}, {}, None
        if stamp is None:
            self.error = f'{self.path}: missing'
            return
        try:
            with open(self.path, encoding='utf-8') as handle:
                document = json.load(handle)
            names = document.get('names') if isinstance(document, dict) else None
            if not isinstance(names, dict):
                raise NamesError(f'{self.path}: expected {{"names": {{raw: display, ...}}}}')
            for raw, value in names.items():
                if not raw or CONTROL.search(raw):
                    raise NamesError(f'{self.path}: {raw!r}: a raw name is text with no control characters')
                entries = [_entry(raw, item, self.path) for item in (value if isinstance(value, list) else [value])]
                self.raw[raw] = entries
                for entry in entries:
                    self.display.setdefault(bare(entry.name), []).append((raw, entry))
        except (OSError, ValueError, NamesError) as error:
            self.raw, self.display = {}, {}
            self.error = str(error)

    def plain(self, raw: str) -> str | None:
        """The display name of a raw token that names it everywhere, or None."""
        for entry in self.raw.get(raw, ()):
            if entry.plain:
                return entry.name
        return None

    def owner_matches(self, wanted: str, owner) -> bool:
        return isinstance(owner, str) and (owner == wanted or self.plain(owner) == wanted)

    def for_row(self, raw: str, owner=None, kind=None, size=None) -> str | None:
        """The display name of a row's raw name: a plain entry, or one whose owner, type and size match."""
        for entry in self.raw.get(raw, ()):
            if entry.owner is not None and not self.owner_matches(entry.owner, owner):
                continue
            if entry.type is not None and entry.type != kind:
                continue
            if entry.size is not None and (isinstance(size, bool) or entry.size != size):
                continue
            return entry.name
        return None

    def owners(self, owner: str) -> list[str]:
        """An entry's owner and the raw names it stands for."""
        out = [owner]
        out += [raw for raw, entry in self.display.get(bare(owner), ()) if entry.plain and raw not in out]
        return out

    def text(self) -> str:
        """The map as the agent's dict rows (names.txt), one a line: raw<tab>display for a plain entry, else
        raw<tab>display<tab>owners<tab>type<tab>size (owners: the entry's owner and the raw names it stands for);
        '' for an empty or broken map. Built once per map version."""
        self.fresh()
        if self._text is not None and self._text[0] == self.version:
            return self._text[1]
        lines = []
        for raw, entries in self.raw.items():
            for entry in entries:
                if entry.plain:
                    lines.append(f'{raw}\t{entry.name}\n')
                else:
                    owners = ' '.join(self.owners(entry.owner)) if entry.owner else ''
                    size = '' if entry.size is None else str(entry.size)
                    lines.append(f'{raw}\t{entry.name}\t{owners}\t{entry.type or ""}\t{size}\n')
        self._text = (self.version, ''.join(lines))
        return self._text[1]


def names_file(exe: str) -> str:
    """The names file an agent in `exe` (without .exe) loads: <home>/mods/<exe>/names.txt."""
    return paths.under('mods', exe, NAMES_FILE)


def file_rows(exe: str) -> int | None:
    """The rows in exe's names file, or None when it has none."""
    try:
        with open(names_file(exe), 'rb') as handle:
            return sum(1 for line in handle if line.strip())
    except OSError:
        return None


@dataclass
class Member:
    owner: str
    offset: int
    type: str
    name: str
    timestamp: int
    line: int


class NativeFile:
    """The host's native members file: read again when it changes."""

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


@dataclass
class HostNames:
    """The host's names config (enabled): the map, the native members file and the labels files."""
    config: str
    map: NameMap | None = None
    native: NativeFile | None = None
    labels: list[str] = field(default_factory=list)
    targets: tuple[str, ...] = ()   # the exe names (lower case, no .exe) the names apply to; () every target
    _prelude: tuple | None = None
    _published: dict = field(default_factory=dict)   # exe (lower case) -> the map version written for it

    def serves(self, agent) -> bool:
        """The names apply to this agent (targets.Agent)."""
        return not self.targets or (agent is not None and (agent.name or '').lower() in self.targets)

    def prelude(self) -> str | None:
        """What every chunk call carries after the library: the native members (P.natives_set), or None."""
        if self.native is None:
            return None
        self.native.fresh()
        members = tuple((m.owner, m.offset, m.type, m.name, m.timestamp, m.line) for m in self.native.members)
        if self._prelude is None or self._prelude[0] != members:
            text = ('local P = unreal and unreal._\nif not P or not P.natives_set then return end\n'
                    f'P.natives_set{_lua_value(members)}\n')
            self._prelude = (members, text)
        return self._prelude[1]

    def publish(self, exe: str | None) -> str | None:
        """Writes the map to exe's names file (names_file) when its text differs, so an agent injected later
        loads it; once per map version and exe. It overwrites whatever names file that exe had (on a dev machine
        the host's map is the one source), through a temporary file in the same folder replaced in one step. The
        path written, or None (no exe, no map, an empty or broken map, the same text there, or a write that
        failed)."""
        if not exe or self.map is None:
            return None
        text = self.map.text()
        key = exe.lower()
        if not text or self._published.get(key) == self.map.version:
            return None
        self._published[key] = self.map.version
        path = names_file(exe)
        try:
            with open(path, encoding='utf-8', newline='') as handle:
                if handle.read() == text:
                    return None
        except (OSError, UnicodeDecodeError):
            pass
        temporary = None
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix=NAMES_FILE + '.', suffix='.tmp', dir=os.path.dirname(path))
            with open(descriptor, 'w', encoding='utf-8', newline='') as handle:
                handle.write(text)
            os.replace(temporary, path)
        except OSError:
            if temporary is not None:
                try:
                    os.remove(temporary)
                except OSError:
                    pass
            return None
        return path

    # Results
    def rename(self, value):
        """A result with display names: (value, {display: raw} for every name renamed outside a row's own)."""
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
                shown = known.plain(item)
                if shown is None:
                    return item
                names[shown] = item
                return shown
            if isinstance(item, list):
                return [walk(element, depth + 1) for element in item]
            if not isinstance(item, dict) or ref_text(item) is not None:
                return item
            out = {}
            for key, element in item.items():
                if key in ROW_NAME_KEYS and isinstance(element, str) and 'raw' not in item:
                    shown = known.for_row(element, item.get('owner'), item.get('type'), item.get('size'))
                    if shown is not None:
                        out[key], out['raw'] = shown, element
                        continue
                value = walk(element, depth + 1)
                if isinstance(key, str):
                    shown = known.plain(key)
                    if shown is not None and shown not in item and shown not in out:
                        names[shown] = key
                        out[shown] = value
                        continue
                out[key] = value
            return out
        return walk(value, 0), names

    def rename_text(self, text: str) -> tuple[str, dict[str, str]]:
        """A message with each raw word a plain entry names shown by its display name: (text, {display: raw})."""
        if self.map is None or not isinstance(text, str):
            return text, {}
        self.map.fresh()
        if not self.map.raw:
            return text, {}
        names: dict[str, str] = {}

        def swap(found):
            word = found.group(0)
            shown = self.map.plain(word)
            if shown is None:
                return word
            names[shown] = word
            return shown
        return IDENTIFIER.sub(swap, text), names

    def readable_names(self, value) -> dict[str, str]:
        """{raw: display} for every key and text in value that the map names everywhere (a plain entry): what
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
                shown = known.plain(item)
                if shown is not None:
                    out[item] = shown
            elif isinstance(item, list):
                for element in item:
                    walk(element, depth + 1)
            elif isinstance(item, dict):
                for key, element in item.items():
                    walk(key, depth + 1)
                    walk(element, depth + 1)
        walk(value, 0)
        return out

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
            set(section) - {'enabled', 'map', 'native', 'labels', 'targets'}:
        raise NamesError(f'{path}: names is {{"enabled": true|false, "map"?, "native"?, "labels"?, "targets"?}}')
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
    targets = section.get('targets') or []
    if not isinstance(targets, list) or not all(isinstance(name, str) and name for name in targets):
        raise NamesError(f'{path}: names.targets is a list of exe names')
    stems = tuple(name[:-4] if name.lower().endswith('.exe') else name for name in targets)
    host = HostNames(path,
                     NameMap(file(section['map'], 'map')) if 'map' in section else None,
                     NativeFile(file(section['native'], 'native')) if 'native' in section else None,
                     [file(item, 'labels') for item in labels], tuple(stem.lower() for stem in stems))
    for stem in stems:   # before any inject: an agent loads its names file once, at its first session
        host.publish(stem)
    return host


__all__ = ['CONFIG', 'NAMES_FILE', 'NAMES_OFF', 'Entry', 'HostNames', 'Member', 'NameMap', 'NamesError', 'NativeFile', 'bare',
           'file_rows', 'find_config', 'load', 'lua_text', 'names_file']
