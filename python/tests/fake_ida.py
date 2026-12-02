"""A stand-in for the IDA modules reagentlive_ida's session and naming code use, over in-memory databases.

`Server` models what an IDA MCP server does with several databases: one worker per database path (opening an
open path attaches to it), a current database every open with set_current changes for everyone, and calls that
run in one database chosen by instance_id (or the current one when none is given). Each call installs that
database's modules, as its worker would run them.
"""
import contextlib
import json
import sys
import types

USER, AUTO = 1, 2
BADADDR = 0xFFFFFFFFFFFFFFFF


class Database:
    def __init__(self, path, build=None, functions=()):
        self.path = path
        self.names = {}      # ea -> (name, flags)
        self.comments = {}   # ea -> text
        self.nodes = {}      # netnode name -> {'sup': {i: text}, 'blob': bytes}
        self.functions = set(functions)
        self.saves = 0
        if build:
            self.nodes['$ reagentlive build'] = {'sup': {0: json.dumps(build)}, 'blob': None}

    def modules(self):
        db = self

        class Node:
            def __init__(self, name, _index=0, create=False):
                self.name = name
                if create and name not in db.nodes:
                    db.nodes[name] = {'sup': {}, 'blob': None}

            def index(self):
                return 1 if self.name in db.nodes else netnode_module.BADNODE

            def supstr(self, index):
                return db.nodes[self.name]['sup'].get(index)

            def supset(self, index, value):
                db.nodes[self.name]['sup'][index] = value

            def getblob(self, index, tag):
                return db.nodes[self.name]['blob']

            def setblob(self, value, index, tag):
                db.nodes[self.name]['blob'] = bytes(value)

            def kill(self):
                db.nodes.pop(self.name, None)

        netnode_module = types.SimpleNamespace(BADNODE=BADADDR, netnode=Node)

        def set_name(ea, name, flags):
            if any(other == name and at != ea for at, (other, _) in db.names.items()):
                return False
            db.names[ea] = (name, AUTO if flags & 4 else USER)
            return True

        def get_name_ea(_, name):
            return next((ea for ea, (other, _) in db.names.items() if other == name), BADADDR)

        def function(ea):
            start = max((f for f in db.functions if f <= ea < f + 0x100), default=None)
            return types.SimpleNamespace(start_ea=start, flags=0) if start is not None else None

        def set_cmt(ea, text, repeatable):
            db.comments[ea] = text
            return True

        def save_database(path=None, flags=0):
            db.saves += 1
            return True

        return {
            'ida_netnode': netnode_module,
            'ida_name': types.SimpleNamespace(SN_NOCHECK=1, SN_NOWARN=2, SN_AUTO=4, set_name=set_name,
                                              get_name=lambda ea: db.names.get(ea, ('', 0))[0],
                                              get_name_ea=get_name_ea, is_uname=lambda name: True),
            'ida_bytes': types.SimpleNamespace(get_flags=lambda ea: db.names.get(ea, ('', 0))[1],
                                               has_user_name=lambda flags: bool(flags & USER),
                                               has_auto_name=lambda flags: bool(flags & AUTO),
                                               get_cmt=lambda ea, repeatable: db.comments.get(ea),
                                               set_cmt=set_cmt, is_loaded=lambda ea: True),
            'ida_funcs': types.SimpleNamespace(get_func=function, FUNC_LIB=4),
            'ida_nalt': types.SimpleNamespace(is_libitem=lambda ea: False, get_imagebase=lambda: 0,
                                              get_root_filename=lambda: 'Game.exe'),
            'ida_idaapi': types.SimpleNamespace(BADADDR=BADADDR),
            'ida_loader': types.SimpleNamespace(PATH_TYPE_IDB=1, get_path=lambda kind: db.path,
                                                save_database=save_database),
            'idautils': types.SimpleNamespace(Names=lambda: sorted((ea, name) for ea, (name, _) in db.names.items())),
            'ida_kernwin': types.SimpleNamespace(warning=lambda text: None, ask_file=lambda *args: None),
        }

    @contextlib.contextmanager
    def active(self):
        """This database's modules installed, as its worker runs a call."""
        saved = {name: sys.modules.get(name) for name in self.modules()}
        sys.modules.update(self.modules())
        try:
            yield self
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module


class Server:
    """One IDA MCP server shared by several agents (see the module docstring)."""

    def __init__(self):
        self.instances = {}   # instance id -> Database
        self.current = None

    def open_database(self, path, set_current=True, **made):
        for instance, database in self.instances.items():
            if database.path == path:
                break
        else:
            instance = f'i{len(self.instances) + 1}'
            self.instances[instance] = Database(path, **made)
        if set_current or self.current is None:
            self.current = instance
        return instance

    def execute(self, call, instance_id=None):
        """Runs call() in the database instance_id names, else the current one, as execute_python does."""
        with self.instances[instance_id or self.current].active():
            return call()
