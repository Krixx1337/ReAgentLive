"""The structural digest: what stands for a value past `max_chars`.

A chunk returns arbitrary tables, so the digest knows no verb. It shows the
value's shape (each path with its types, entry counts and characters, array
elements and wide maps folded into one path), the first rows of its main list,
and how to get the rest. The cutting logic is the earlier version's :
characters per folded path, the main list as the part holding most of the
value, rows kept while they fit three quarters of the budget, and a way on
that is never a dead end.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..printers import ref_text
from .render import DEFAULT_OPTIONS, Options, display, dumps, entries, is_ext, kind

MAX_NAMED_KEYS = 32      # A map with more keys folds them into one path, as an array's elements.
MAX_SCALAR_TEXT = 160    # A top-level scalar shows its value up to this many characters.
MAX_SHAPE_LINES = 60
DOMINANT = 0.6           # A map member holding this share of the map is where the rows are.
MIN_CUT_ROW = 40         # Below this much room a first row that does not fit is not shown cut.

LUA_KEYWORDS = frozenset(
    'and break do else elseif end false for function global goto if in local nil not or repeat return then '
    'true until while'.split())
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\Z')


def segment(key) -> str:
    """One step of a Lua path: `.name`, `["odd key"]`, `[3]`."""
    if isinstance(key, str):
        if IDENTIFIER.match(key) and key not in LUA_KEYWORDS:
            return '.' + key
        return '[' + dumps(key) + ']'
    if isinstance(key, bool):
        return '[true]' if key else '[false]'
    if isinstance(key, (int, float)):
        return f'[{key!r}]'
    return '[?]'


def lua_path(root: str, keys) -> str:
    return root + ''.join(segment(k) for k in keys)


def size(value, options: Options = DEFAULT_OPTIONS, address: bool = False) -> int:
    return len(dumps(display(value, options, address)))


def is_container(value) -> bool:
    """A map or array; a ref renders as its printer's text, so it is a scalar here."""
    if isinstance(value, dict):
        return ref_text(value) is None
    return isinstance(value, (list, tuple)) and not is_ext(value)


def members(value, options: Options, address: bool):
    """A container's entries: (key, display key, value, address)."""
    if isinstance(value, dict):
        return [(k, shown, v, options.is_address_key(k)) for k, shown, v in entries(value, options)]
    return [(i, None, v, address) for i, v in enumerate(value, 1)]


@dataclass
class Node:
    """One folded path of the value."""
    path: str
    depth: int
    parent: str | None = None
    types: dict[str, int] = field(default_factory=dict)  # type -> values of it here
    entries: int = 0                                     # Entries over every container folded here.
    chars: int = 0
    scalar: str | None = None                            # A top-level scalar's text, or a small map's.


def scalars_only(items) -> bool:
    return all(not is_container(member) for _, _, member in items)


class Profile:
    """Characters, types and counts per folded path, as `render_value` prints the value."""

    def __init__(self, value, options: Options = DEFAULT_OPTIONS):
        self.options = options
        self.nodes: dict[str, Node] = {}
        self.chars = self._walk(value, 'value', 0, False, None)

    def _node(self, path: str, depth: int, parent: str | None) -> Node:
        node = self.nodes.get(path)
        if node is None:
            node = self.nodes[path] = Node(path, depth, parent)
        return node

    def _walk(self, value, path: str, depth: int, address: bool, parent: str | None) -> int:
        node = self._node(path, depth, parent)
        name = kind(value, address)
        node.types[name] = node.types.get(name, 0) + 1
        if name == 'map':
            items = entries(value, self.options)
            folded = len(items) > MAX_NAMED_KEYS
            total = 2 + max(len(items) - 1, 0)
            for key, shown, member in items:
                fold = folded or not isinstance(key, str)
                child = path + ('[]' if fold else segment(key))
                total += len(dumps(shown)) + 1 + self._walk(member, child, depth + 1,
                                                            self.options.is_address_key(key), path)
            node.entries += len(items)
            # A small map of scalars near the top (counts per kind, say) shows its value when it is the only
            # value on its path.
            if depth <= 2 and sum(node.types.values()) == 1 and items and scalars_only(items) and \
                    total <= MAX_SCALAR_TEXT:
                node.scalar = dumps(display(value, self.options, address))
            else:
                node.scalar = None
        elif is_container(value):
            total = 2 + max(len(value) - 1, 0)
            for member in value:
                total += self._walk(member, path + '[]', depth + 1, address, path)
            node.entries += len(value)
        else:
            text = dumps(display(value, self.options, address))
            total = len(text)
            if depth <= 1 and len(text) <= MAX_SCALAR_TEXT:
                node.scalar = text
        node.chars += total
        return total

    def shape_lines(self, room: int) -> list[str]:
        """The shape, top levels first, in at most `room` characters; a small map shown whole hides its
        members' lines."""
        whole = {path for path, node in self.nodes.items() if node.scalar is not None and 'map' in node.types}

        def hidden(node: Node) -> bool:
            up = node.parent
            while up is not None:
                if up in whole:
                    return True
                up = self.nodes[up].parent
            return False
        order = [n for n in sorted(self.nodes.values(), key=lambda n: n.depth) if not hidden(n)]  # Stable.
        lines: list[str] = []
        used = 0
        for at, node in enumerate(order):
            line = shape_line(node)
            if lines and (used + len(dumps(line)) + 1 > room or len(lines) >= MAX_SHAPE_LINES):
                lines.append(f'... {len(order) - at} more paths')
                break
            lines.append(line)
            used += len(dumps(line)) + 1
        return lines


def shape_line(node: Node) -> str:
    types = list(node.types.items())
    if len(types) == 1 and types[0][1] == 1:
        text = types[0][0]
    else:
        text = ' '.join(f'{count} {name}' for name, count in types)
    if 'map' in node.types or 'array' in node.types:
        text += f', {node.entries} ' + ('entry' if node.entries == 1 else 'entries')
    text += f', {node.chars} chars'
    if node.scalar is not None:
        text += f' = {node.scalar}'
    return f'{node.path}: {text}'


def main_list(value, options: Options = DEFAULT_OPTIONS):
    """Where the rows are: (keys from the root, the container, its address flag), or None.
    A map whose one member holds most of it, or a one-element array, leads on into that member."""
    keys: list = []
    address = False
    while is_container(value) and value:
        items = members(value, options, address)
        if len(items) == 1 and is_container(items[0][2]) and items[0][2]:
            key, _, value, address = items[0]
            keys.append(key)
            continue
        if isinstance(value, dict):
            sizes = [size(v, options, a) for _, _, v, a in items]
            big = max(range(len(items)), key=sizes.__getitem__)
            whole = size(value, options, address)
            key, _, member, member_address = items[big]
            if sizes[big] >= whole * DOMINANT and is_container(member) and member:
                keys.append(key)
                value, address = member, member_address
                continue
        return keys, value, address
    return None


@dataclass
class Digest:
    """The digest as the document's `digest` map (`body`: chars, shape, rows or text, more), the
    entries in its main list (`total`, None when there is none) and the rows it shows."""
    body: dict
    total: int | None
    shown: int

    def drop(self) -> bool:
        """One row fewer, else one shape line fewer; False when nothing is left to drop."""
        rows = self.body.get('rows')
        first = rows.get('first') if rows else None
        if first:
            if isinstance(first, dict):
                first.pop(next(reversed(first)))
            else:
                first.pop()
            self.shown -= 1
            rows['shown'] = self.shown
            return True
        text = self.body.get('text')
        if text and text['shown']:
            text['shown'] //= 2
            text['first'] = text['first'][:text['shown']]
            self.shown = text['shown']
            return True
        shape = self.body.get('shape') or []
        if len(shape) > 1:
            shape.pop()
            return True
        return False


def round_up(chars: int) -> int:
    """A max_chars the whole value fits in, with a margin."""
    return (chars + chars // 10 + 999) // 1000 * 1000


def more(keys, rows, total: int, shown: int, session: str | None, chars: int, text_root: bool,
         hint: str | None = None) -> list[str]:
    """How to get the rest: a sentence, then the Lua chunks to run over `last` when a session kept it."""
    whole = f'max_chars {round_up(chars)} shows it whole'
    if session is None:
        if hint:
            return [f'This tool keeps no session: {hint}; {whole}.']
        return ['This call named no session, so its value was not kept. Rerun it with a session name '
                f'to keep it as `last`, or narrow the chunk (fewer rows, fewer fields); {whole}.']
    path = lua_path('last', keys) if keys is not None else 'last'
    lines = [f'The whole value is `last` in session {dumps(session)}. Refine it there with another chunk:']
    if text_root:
        lines.append(f'return {path}:sub({shown + 1}, {shown * 2 or 1000})  -- more of the text')
    elif isinstance(rows, dict):
        lines.append(f'local n = 0 for _ in pairs({path}) do n = n + 1 end return n  -- count')
        lines.append(f'return {path}[key]  -- one entry')
    else:
        step = max(shown, 20)
        lines.append(f'return #{path}  -- count')
        lines.append(f'return {{table.unpack({path}, {shown + 1}, {min(total, shown + step)})}}'
                     f'  -- rows {shown + 1} to {min(total, shown + step)}')
    if text_root:
        lines.append(f'Or search it with string.find and return only what you need; {whole}.')
    else:
        lines.append(f'Or filter, sort or pick fields in Lua and return only that; {whole}.')
    return lines


def digest(value, chars: int, max_chars: int, session: str | None = None,
           options: Options = DEFAULT_OPTIONS, hint: str | None = None) -> Digest:
    """The digest of `value`, whose rendering took `chars` characters, in about `max_chars`.
    `hint`: how a tool that keeps no session narrows its result."""
    profile = Profile(value, options)
    shape = profile.shape_lines(max(max_chars // 4, 400))
    found = main_list(value, options)
    text_root = isinstance(value, str)
    if found is None:
        keys, rows, address = None, None, False
        total = None
    else:
        keys, rows, address = found
        total = len(rows)
    tail = more(keys, rows, total or 0, 0, session, chars, text_root, hint)  # Sized with no rows shown.
    room = max_chars * 3 // 4 - len(dumps(shape)) - len(dumps(tail)) - 120
    body: dict = {'chars': chars, 'shape': shape}
    shown = 0
    if rows is not None:
        used = 0
        first: list | dict = {} if isinstance(rows, dict) else []

        def put(key, data):
            if isinstance(first, dict):
                first[key] = data
            else:
                first.append(data)
        for _, shown_key, member, member_address in members(rows, options, address):
            data = display(member, options, member_address)
            text = dumps(data)
            cost = len(text) + 1 + (len(dumps(shown_key)) + 1 if isinstance(first, dict) else 0)
            if used + cost > room:
                if not shown and room >= MIN_CUT_ROW:
                    put(shown_key, text[:room] + ' ...(row cut)')
                    shown = 1
                break
            put(shown_key, data)
            used += cost
            shown += 1
        body['rows'] = {'of': lua_path('value', keys), 'total': total, 'shown': shown, 'first': first}
    elif text_root and room > 0:
        shown = min(len(value), room)
        while shown and len(dumps(value[:shown])) > room:  # escapes (quotes, control bytes) take more than one
            shown = shown * room // len(dumps(value[:shown])) if shown > 1 else 0
        body['text'] = {'shown': shown, 'of': len(value), 'first': value[:shown]}
    body['more'] = more(keys, rows, total or 0, shown, session, chars, text_root, hint)
    return Digest(body, total, shown)
