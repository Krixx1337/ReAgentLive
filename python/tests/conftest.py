import json

import msgpack
import pytest


def wire(value):
    """The value as the client decodes it off the wire."""
    return msgpack.unpackb(msgpack.packb(value, use_bin_type=True), raw=False, strict_map_key=False)


META = ('target', 'status', 'notices')


def result_of(text: str):
    """A tool's value from its one JSON document: without status and notices, unwrapped from result."""
    out = json.loads(text)
    if isinstance(out, dict) and any(key in out for key in META):
        out = {key: value for key, value in out.items() if key not in META}
        if list(out) == ['result']:
            return out['result']
    return out


def error_of(text: str) -> dict:
    """A failed tool's error body."""
    return json.loads(text)['error']


def envelope(value=None, **fields):
    out = {'request_id': 1, 'ok': True, 'first_tick': 5, 'last_tick': 5, 'held_us': 100, 'thread': 'game',
           'truncated': False}
    if value is not None:
        out['value'] = value
    out.update(fields)
    return wire(out)


@pytest.fixture(autouse=True)
def names_files(tmp_path_factory, monkeypatch):
    """Names files (names.names_file) go to a scratch folder, never the user's mods folders."""
    import os
    from reagentlive import names
    root = tmp_path_factory.mktemp('names-home')
    monkeypatch.setattr(names, 'names_file', lambda exe: os.path.join(root, 'mods', exe, names.NAMES_FILE))
    return root


@pytest.fixture
def agent_names_file(names_files):
    """A names file with a row for this process's exe, as an earlier run left one for a fake agent here: the
    agent may hold names, so a client with the host's names off turns them off (verbs.Tools.holds_names)."""
    import os
    from reagentlive import names
    from reagentlive.client import status
    from reagentlive.verbs.targets import exe_stem
    path = names.names_file(exe_stem(status.process_name(os.getpid())))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as handle:
        handle.write('_aaa\tHealth\n')
    return path


@pytest.fixture
def rows():
    return [{'a': 0x7ff600001000 + i * 16, 'name': f'Obj_{i}', 'hp': i} for i in range(3000)]


@pytest.fixture
def fake():
    """A fake agent in this process (tests/fake_agent.py), under its own prefix."""
    from fake_agent import FakeAgent
    agent = FakeAgent()
    try:
        yield agent
    finally:
        agent.close()


@pytest.fixture
def target(fake):
    """Where the client connects: (prefix, pid). The fake agent's today; the
    integration step points it at a real host with REAGENTLIVE_TARGET=<prefix>:<pid>."""
    import os
    named = os.environ.get('REAGENTLIVE_TARGET')
    if named:
        prefix, _, pid = named.rpartition(':')
        return prefix, int(pid)
    return fake.prefix, fake.pid


# Tests that assert on wall-clock timing, CPU time or stalls flake when other workers load the
# machine. They carry the `timing` marker: the parallel pass skips them (`-n auto -m "not timing"`)
# and a second pass runs only them, alone (`-m timing`).
TIMING_MODULES = ('test_lifecycle',)


def pytest_collection_modifyitems(items):
    for item in items:
        if item.module.__name__ in TIMING_MODULES:
            item.add_marker(pytest.mark.timing)
