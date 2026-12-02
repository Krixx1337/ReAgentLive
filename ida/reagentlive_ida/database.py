"""What a database keeps for ReAgentLive (netnodes: its build, console row, workspace binding, who named what),
the flags of a name from a file, and saving it. IDA only."""
import json

_NODE = '$ reagentlive build'  # The database's build, so add_saved refuses another one.
_CONSOLE_NODE = '$ reagentlive console'  # The latest save's console row: fetch, workspace and finish default to it.


def _auto_name():
    """IDA: set_name flags for a name from a file, not the user's (export_names skips it)."""
    import ida_name
    return ida_name.SN_AUTO | ida_name.SN_NOCHECK | ida_name.SN_NOWARN


def recorded_console():
    """IDA: the console row the database's saves recorded, {path, labels, names}, or None (a full
    database: no save recorded one)."""
    import ida_netnode

    node = ida_netnode.netnode(_CONSOLE_NODE, 0, False)
    if node.index() == ida_netnode.BADNODE or not node.supstr(0):
        return None
    return json.loads(node.supstr(0))


_PROJECT_NODE = '$ reagentlive project'  # The installed workspace configure() bound this database to.
_NAMERS_NODE = '$ reagentlive namers'  # Which agent gave each name rl.name set: {"0x..": agent}.


def _node(name, create):
    import ida_netnode

    node = ida_netnode.netnode(name, 0, create)
    return None if node.index() == ida_netnode.BADNODE else node


def recorded_project():
    """IDA: the installed workspace folder configure() bound this database to, or None."""
    node = _node(_PROJECT_NODE, False)
    return (node.supstr(0) or None) if node else None


def keep_project(path):
    """IDA: bind the database to an installed workspace folder (None clears it). In the database, not in a
    module global: agents sharing one IDA server share its Python modules, not their intent."""
    node = _node(_PROJECT_NODE, path is not None)
    if node is None:
        return
    if path is None:
        node.kill()
    else:
        node.supset(0, str(path))


def namers():
    """IDA: {address: agent} for the names rl.name gave with an agent."""
    node = _node(_NAMERS_NODE, False)
    blob = node.getblob(0, 'N') if node else None
    if not blob:
        return {}
    return {int(address, 16): agent for address, agent in json.loads(bytes(blob).decode('utf-8')).items()}


def keep_namer(ea, agent):
    """IDA: record that `agent` gave the name at `ea` (None: nobody now)."""
    named = namers()
    if agent:
        named[ea] = agent
    else:
        named.pop(ea, None)
    node = _node(_NAMERS_NODE, True)
    node.setblob(json.dumps({f'{a:#x}': who for a, who in sorted(named.items())}).encode('utf-8'), 0, 'N')


def database_file():
    """IDA: the open database's file path, or None."""
    import ida_loader

    return ida_loader.get_path(ida_loader.PATH_TYPE_IDB) or None


def save_database():
    """IDA: write the open database to disk now (packed), so a crashed agent or worker loses little.
    True when IDA saved it."""
    import ida_loader

    try:
        return bool(ida_loader.save_database(None, 0))
    except Exception:  # noqa: BLE001 - some IDA editions refuse saving; the work itself stands.
        return False
