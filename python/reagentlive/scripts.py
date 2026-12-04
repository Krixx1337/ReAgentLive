"""The scripts an agent can run by path: the shipped, game-free ones in `lua/` (not `lua/lib/`, the
library built into the agent's DLL) and a host's own folders (`REAGENTLIVE_SCRIPTS`, separated by `os.pathsep`, and a
`--project` folder's `lua/`).
`describe` lists them one line each from their headers, so an agent looks for a script before writing one.

A header is the file's leading `--` comment: `<name>.lua: <purpose>`, then `args:`, `returns:`,
`example:` and `needs:` lines (a shipped script's example names it from the checkout's root, `lua/...`;
pass the `file` that `describe` lists, which is where it sits from the working folder). A library file's header lists the functions it defines, one entry each
(`-- unreal.each{class, fields}: one row per object`), and `describe` lists those too (`library`)."""
import os
import re

from ._resources import lua_root

SHIPPED = str(lua_root())
FOLDERS_ENV = 'REAGENTLIVE_SCRIPTS'
MAX_HEADER_LINES = 40
_ADDED: list[str] = []


def add_folder(path: str):
    """A host project's script folder (verbs/project.py), listed after the environment's."""
    path = os.path.abspath(path)
    if path not in _ADDED:
        _ADDED.append(path)


def folders() -> list[str]:
    """The shipped folder, then the host's."""
    extra = [path for path in os.environ.get(FOLDERS_ENV, '').split(os.pathsep) if path]
    return [SHIPPED] + extra + [path for path in _ADDED if path not in extra]


def header(path: str) -> dict:
    """`purpose` and `needs` from a script's header (empty when it has none)."""
    lines = []
    with open(path, encoding='utf-8', errors='replace') as handle:
        for line in handle:
            if not line.startswith('--') or len(lines) >= MAX_HEADER_LINES:
                break
            lines.append(line[2:].strip())
    out = {}
    if lines:
        first = lines[0]
        name = os.path.basename(path) + ':'
        out['purpose'] = first[len(name):].strip() if first.startswith(name) else first
    for line in lines:
        if line.startswith('needs:'):
            out['needs'] = line[len('needs:'):].strip()
    return out


def _shown(path: str) -> str:
    """The path as `file` takes it: relative to the working folder when inside it."""
    try:
        relative = os.path.relpath(path)
    except ValueError:  # another drive
        return path
    return path if relative.startswith('..') else relative


def index(filter: str = '', roots: list[str] | None = None) -> list[dict]:
    """Every script under the folders whose path or purpose holds `filter` (any case): {file, purpose, needs}."""
    want = (filter or '').lower()
    rows = []
    for root in roots if roots is not None else folders():
        if not os.path.isdir(root):
            continue
        for folder, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if not (folder == root and d == 'lib'))
            for name in sorted(files):
                if not name.endswith('.lua'):
                    continue
                path = os.path.join(folder, name)
                row = {'file': _shown(path).replace(os.sep, '/'), **header(path)}
                text = (row['file'] + ' ' + row.get('purpose', '')).lower()
                if want in text:
                    rows.append(row)
    return rows


# A library header's entry: `-- ns.name(...)` or `-- ns.name{...}`, its brackets balanced, then `: ` and the
# doc; lines indented by three spaces carry it on, and `; ns.other(...): ` starts another on the same line.
_ENTRY = re.compile(r'([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)\s*[({]')
_INLINE = re.compile(r';\s+(?=[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\s*[({])')
MAX_DOC = 200


def _entry(text: str) -> tuple[str, str, str] | None:
    """(name, signature, doc) for `ns.fn(args): doc`, or None when the text is not one."""
    match = _ENTRY.match(text)
    if not match:
        return None
    depth, end = 0, None
    for at in range(match.end() - 1, len(text)):
        if text[at] in '({[':
            depth += 1
        elif text[at] in ')}]':
            depth -= 1
            if depth == 0:
                end = at + 1
                break
    if end is None or not text[end:].startswith(': '):
        return None
    doc = ' '.join(text[end + 2:].split()).rstrip(';.')
    if len(doc) > MAX_DOC:
        doc = doc[:MAX_DOC - 3].rstrip() + '...'
    return match.group(1), ' '.join(text[:end].split()), doc


def library_entries(path: str) -> list[tuple[str, str, str]]:
    """The functions a library file's header lists: (name, signature, doc), in the header's order."""
    texts, current = [], None
    with open(path, encoding='utf-8', errors='replace') as handle:
        for line in handle:
            if not line.startswith('--'):
                break
            body = line[2:].rstrip()
            if body.startswith('   ') and current is not None:
                current.append(body.strip())
                continue
            current = None
            if body.startswith(' ') and _ENTRY.match(body[1:]):
                current = [body[1:]]
                texts.append(current)
    out = []
    for parts in texts:
        for text in _INLINE.split(' '.join(parts)):
            found = _entry(text.strip())
            if found:
                out.append(found)
    return out


def library(filter: str = '', roots: list[str] | None = None) -> list[dict]:
    """The library functions whose name holds `filter` (any case), from the headers of the shipped library
    (`lua/lib/`, built into the agent's DLL) and each host folder's `lib/` (give its file to use one):
    {fn (the signature), doc (cut at MAX_DOC), file (a host library's)}."""
    want = (filter or '').lower()
    rows = []
    for root in roots if roots is not None else folders():
        lib = os.path.join(root, 'lib')
        if not os.path.isdir(lib):
            continue
        for folder, dirs, files in os.walk(lib):
            dirs.sort()
            for name in sorted(files):
                if not name.endswith('.lua'):
                    continue
                path = os.path.join(folder, name)
                for fn, signature, doc in library_entries(path):
                    if want in fn.lower():
                        row = {'fn': signature, 'doc': doc}
                        if os.path.normcase(root) != os.path.normcase(SHIPPED):
                            row['file'] = _shown(path).replace(os.sep, '/')
                        rows.append(row)
    return rows
