"""The Unreal engine module's Python, registered with the core as `ENGINE` (engines.py): its verbs (verbs.py)
served as MCP tools (tools.py) and CLI commands (cli.py), and the `ue` ref printer (printer.py). Beside them:
the Blueprint bytecode decoder (kismet.py), the labels, layout and SDK exports (export.py), assets_export
(assets.py) and the ue tests' capture fixture (capture.py)."""
from ..engines import Engine
from . import cli, printer, tools

ENGINE = Engine('ue', tools=tools.TOOLS, commands=cli.COMMANDS, printers={'ue': printer.ref_text},
                parsers=(printer.parse_ref,), string_lists=tools.STRING_LISTS)

__all__ = ['ENGINE']
