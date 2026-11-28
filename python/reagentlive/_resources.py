"""Paths to installed Lua files or their canonical tree in a source checkout."""
from pathlib import Path

_PACKAGE = Path(__file__).resolve().parent


def source_checkout() -> Path | None:
    """The public source root when Python imports directly from its source tree."""
    if _PACKAGE.parent.name == 'python':
        root = _PACKAGE.parent.parent
        if (root / 'pyproject.toml').is_file() and (root / 'lua').is_dir():
            return root
    return None


def lua_root() -> Path:
    """A directory on disk so discovered scripts can still be passed as file paths."""
    installed = _PACKAGE / 'lua'
    if installed.is_dir():
        return installed
    checkout = source_checkout()
    return checkout / 'lua' if checkout is not None else installed
