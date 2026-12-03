"""Per-build IDA workspaces: the store's files and locks (reagentlive.ida_store), the workspace the client
opens (ida_workspace.prepare over stand-in code tools), and IDA's side in a shared database (reagentlive_ida
over fake_ida): agents interleaved on one database by instance_id, naming conflicts, the lock fallbacks,
fresh isolation."""
import asyncio
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

import fake_ida
import reagentlive_ida as rl
from test_ida_fetch import BUILD, FAKE_CLI

from reagentlive import ida_store, ida_workspace

BASE = BUILD['base']
F1, F2, F3 = BASE + 0x1000, BASE + 0x2000, BASE + 0x3000


def save_lines(starts, build=BUILD):
    """A save of the functions at `starts` (one `ret` each), as the helper writes it."""
    rows = [json.dumps({'row': 'function', 'module': build['module'], 'module_size': build['module_size'],
                        'timestamp': build['timestamp'], 'base': hex(build['base']), 'start': hex(at),
                        'end': hex(at + 1)}) for at in starts]
    rows += [json.dumps({'row': 'code', 'address': hex(at), 'rva': hex(at - build['base']), 'bytes': 'c3'})
             for at in starts]
    return rows


@contextlib.contextmanager
def held(path_lock):
    """Holds a lock from another thread (another agent) until the block ends."""
    taken, done = threading.Event(), threading.Event()

    def hold():
        with path_lock:
            taken.set()
            done.wait(10)

    thread = threading.Thread(target=hold)
    thread.start()
    taken.wait(5)
    try:
        yield
    finally:
        done.set()
        thread.join()


class Home(unittest.TestCase):
    """A private REAGENTLIVE_HOME and a short lock timeout for every test."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.enterContext(mock.patch.dict(os.environ, {'REAGENTLIVE_HOME': os.path.join(self.dir, 'home')}))
        self.enterContext(mock.patch.object(ida_store, 'LOCK_SECONDS', 0.3))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def store(self, mode='shared', labels=()):
        """A store as ida_workspace makes it: the seed save, the manifest."""
        folder = ida_store.store_dir(BUILD) if mode == 'shared' else ida_store.fresh_dir()
        if mode == 'fresh':
            self.addCleanup(shutil.rmtree, folder, True)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, ida_store.SEED), 'w') as handle:
            handle.write('\n'.join(save_lines([F1])) + '\n')
        ida_store.write_manifest(folder, {'mode': mode, 'prefix': 'test-pref', 'labels': list(labels)})
        return folder


class Store(Home):
    def test_paths_follow_the_build_key_and_the_database_wins_over_the_seed(self):
        folder = ida_store.store_dir(BUILD)
        self.assertEqual(folder, os.path.join(self.dir, 'home', 'ida', 'game.exe-00000007-1000'))
        self.assertIsNone(ida_store.database_path(folder))
        self.store()
        self.assertEqual(ida_store.database_path(folder), os.path.join(folder, ida_store.SEED))
        open(os.path.join(folder, ida_store.DATABASE), 'w').close()
        self.assertEqual(ida_store.database_path(folder), os.path.join(folder, ida_store.DATABASE))
        self.assertEqual(ida_store.store_of(os.path.join(folder, ida_store.DATABASE)), folder)
        self.assertIsNone(ida_store.store_of(os.path.join(self.dir, 'loose.i64')))
        self.assertEqual(ida_store.lock_root(folder, {'mode': 'shared'}), os.path.dirname(folder))

    def test_saves_are_numbered_and_counted(self):
        folder = self.store()
        save = os.path.join(self.dir, 'fetch_0.jsonl')
        open(save, 'w').write('\n'.join(save_lines([F2])) + '\n')
        first, second = ida_store.add_save(folder, save), ida_store.add_save(folder, save)
        self.assertEqual([os.path.basename(p) for p in (first, second)], ['0000-fetch_0.jsonl', '0001-fetch_0.jsonl'])
        self.assertEqual(ida_store.read_manifest(folder)['saves'], 2)

    def test_a_held_lock_times_out_and_a_released_one_is_taken(self):
        folder = self.store()
        with held(ida_store.store_lock(folder)):
            with self.assertRaises(ida_store.LockTimeout):
                ida_store.add_save(folder, os.path.join(folder, ida_store.SEED))
            with self.assertRaises(ida_store.LockTimeout):
                ida_store.update_manifest(folder, lambda m: m.update(x=1))
        ida_store.update_manifest(folder, lambda m: m.update(x=1))
        self.assertEqual(ida_store.read_manifest(folder)['x'], 1)

    def test_saves_concatenate_into_one_loadable_file(self):
        one, two = os.path.join(self.dir, 'a'), os.path.join(self.dir, 'b')
        open(one, 'w').write('\n'.join(save_lines([F1, F2])) + '\n')
        open(two, 'w').write('\n'.join(save_lines([F2, F3])) + '\n')
        out = os.path.join(self.dir, 'seed')
        ida_store.concatenate([one, two], out)
        plan = rl.parse(open(out).read().splitlines())
        self.assertEqual([start for start, _ in plan['functions']], [F1, F2, F3])
        self.assertTrue(rl.accept_file(types.SimpleNamespace(seek=lambda at: None, read=lambda n: open(out).read(n)),
                                       out))

    def test_seed_addresses_are_functions_by_rank_each_once(self):
        rows = [{'kind': 'exec', 'rva': '0x30'}, {'kind': 'user', 'rva': '0x20'}, {'kind': 'global', 'rva': '0x10'},
                {'kind': 'vtable', 'rva': '0x40'}, {'kind': 'exec', 'rva': '0x20'}]
        self.assertEqual(ida_store.seed_addresses(rows, 0x1000), [0x1020, 0x1030])


class FakeCode:
    """The code tools prepare uses: a target holding BUILD, disasm saves of one function each."""

    def __init__(self, labels=(), target=True):
        self.labels, self.target, self.saved, self.ports = list(labels), target, [], []
        self.client = types.SimpleNamespace(prefix='test-pref')
        self.cache = self

    async def _value(self, chunk):
        if not self.target:
            raise ida_workspace.CallFailed('agent', 'no agent running')
        return [{'name': BUILD['module'], 'base': BASE, 'size': BUILD['module_size']}]

    async def get(self, client, base):
        return types.SimpleNamespace(module=BUILD['module'], size=BUILD['module_size'],
                                     timestamp=BUILD['timestamp'], base=BASE, key='k')

    async def port_labels(self, snapshots, notices):
        self.ports.append(snapshots)
        return []

    async def call(self, verb, args, max_chars=None):
        at = int(args['addr'], 16)
        self.saved.append((at, args['save'].get('labels')))
        open(args['save']['file'], 'w').write('\n'.join(save_lines([at])) + '\n')
        return types.SimpleNamespace(ok=True, text='{}')


def prepare(code, **kw):
    return asyncio.run(ida_workspace.prepare(types.SimpleNamespace(code=code, client=code.client), **kw))


class Workspace(Home):
    def labels(self):
        path = os.path.join(self.dir, 'labels.jsonl')
        rows = [{'module': 'GAME.EXE', 'module_size': 4096, 'timestamp': 7, 'rva': hex(F2 - BASE), 'name': 'Two',
                 'kind': 'user'},
                {'module': 'Game.exe', 'module_size': 4096, 'timestamp': 7, 'rva': hex(F3 - BASE), 'name': 'Three',
                 'kind': 'exec'},
                {'module': 'Game.exe', 'module_size': 8192, 'timestamp': 6, 'rva': '0x50', 'name': 'Old',
                 'kind': 'user'}]
        open(path, 'w').write(''.join(json.dumps(row) + '\n' for row in rows))
        return path

    def test_shared_is_made_and_seeded_once_then_attached(self):
        code = FakeCode([self.labels()])
        first = prepare(code)
        self.assertTrue(first['created'])
        self.assertEqual(first['open'], os.path.join(ida_store.store_dir(BUILD), ida_store.SEED))
        self.assertEqual(first['seeded']['labelled'], 2)
        self.assertEqual(first['seeded']['saved'], 2)
        self.assertEqual([at for at, _ in code.saved], [F2, F3])
        named = os.path.join(first['store'], ida_store.SEED_LABELS)
        self.assertEqual({labels for _, labels in code.saved}, {named})
        self.assertEqual([json.loads(line)['name'] for line in open(named)], ['Two', 'Three'])   # this build's rows
        plan = rl.parse(open(first['open']).read().splitlines())
        self.assertEqual([start for start, _ in plan['functions']], [F2, F3])
        manifest = ida_store.read_manifest(first['store'])
        self.assertEqual((manifest['mode'], manifest['prefix'], manifest['labels']),
                         ('shared', 'test-pref', code.labels))
        second = prepare(FakeCode([self.labels()]))
        self.assertFalse(second['created'])
        self.assertEqual(second['open'], first['open'])
        self.assertNotEqual(second['agent'], first['agent'])

    def test_the_seed_is_capped(self):
        code = FakeCode([self.labels()])
        out = asyncio.run(ida_workspace.prepare(types.SimpleNamespace(code=code, client=code.client), cap=1))
        self.assertEqual((out['seeded']['saved'], out['seeded']['capped']), (1, 1))

    def test_fresh_is_private_and_cold_unless_seeded(self):
        code = FakeCode([self.labels()])
        with self.assertRaisesRegex(ValueError, 'give addr'):
            prepare(code, mode='fresh')
        cold = prepare(code, mode='fresh', addr=hex(F1))
        self.addCleanup(shutil.rmtree, cold['store'], True)
        self.assertFalse(cold['store'].startswith(os.path.join(self.dir, 'home')))
        self.assertEqual(code.saved, [(F1, None)])   # no labels: nothing named
        self.assertEqual(ida_store.read_manifest(cold['store'])['labels'], [])
        self.assertEqual(code.ports, [])
        self.assertFalse(os.path.exists(ida_store.store_dir(BUILD)))   # nothing shared made
        seeded = prepare(code, mode='fresh', seed=True)
        self.addCleanup(shutil.rmtree, seeded['store'], True)
        self.assertNotEqual(seeded['store'], cold['store'])
        self.assertEqual(seeded['seeded']['saved'], 2)
        self.assertEqual(ida_store.read_manifest(seeded['store'])['mode'], 'fresh')

    def test_no_target_takes_a_save_alone_and_says_so(self):
        save = os.path.join(self.dir, 'one.jsonl')
        open(save, 'w').write('\n'.join(save_lines([F1])) + '\n')
        with self.assertRaisesRegex(ValueError, 'no target'):
            prepare(FakeCode(target=False))
        out = prepare(FakeCode([self.labels()], target=False), save=save)
        self.assertTrue(out['created'])
        self.assertIn('not pre-seeded', out['notices'][0])
        self.assertNotIn('seeded', out)
        self.assertEqual(open(out['open']).read(), open(save).read())

    def test_a_busy_shared_store_falls_back_to_a_private_one(self):
        folder = ida_store.store_dir(BUILD)
        os.makedirs(folder)
        with held(ida_store.store_lock(folder)):
            out = prepare(FakeCode([self.labels()]))
        self.addCleanup(shutil.rmtree, out['store'], True)
        self.assertNotEqual(out['store'], folder)
        self.assertEqual(out['mode'], 'fresh')
        self.assertIn('busy', out['notices'][-1])
        self.assertIsNone(ida_store.database_path(folder))


class SharedDatabase(Home):
    """IDA's side with two agents on one shared database, through a stand-in IDA MCP server."""

    def setUp(self):
        super().setUp()
        script = os.path.join(self.dir, 'fake_cli.py')
        open(script, 'w').write(FAKE_CLI)
        self.enterContext(mock.patch.dict(os.environ, {'FAKE_LOG': os.path.join(self.dir, 'log')}))
        self.python = [sys.executable, '-I', script]
        self.host = os.path.join(self.dir, 'host-labels.jsonl')
        open(self.host, 'w').write(json.dumps({'module': 'Game.exe', 'module_size': 8192, 'timestamp': 6,
                                               'rva': '0x50', 'name': 'OtherBuild', 'kind': 'user'}) + '\n')
        self.folder = self.store(labels=[self.host])
        self.database = os.path.join(self.folder, ida_store.DATABASE)
        self.server = fake_ida.Server()
        loaded = []

        def add_saved(path):
            plan = rl.parse(open(path).read().splitlines())
            loaded.append([start for start, _ in plan['functions']])
            return {'added': [], 'joined': [], 'cut': [], 'stubs_replaced': []}

        self.loaded = loaded
        self.enterContext(mock.patch.object(rl.session, 'add_saved', add_saved))
        self.enterContext(mock.patch.object(rl.session, '_type_this',
                                            lambda pairs: {'typed': 0, 'skipped': [], 'left': [], 'bodies': []}))

    def open(self, path=None, set_current=True):
        return self.server.open_database(path or self.database, set_current=set_current, build=BUILD,
                                         functions=[F1, F2, F3])

    def finish(self, instance, agent):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.server.execute(lambda: rl.finish(agent=agent, python=self.python), instance)

    def host_rows(self):
        return [json.loads(line) for line in open(self.host)]

    def test_two_agents_interleave_by_instance_id_and_keep_their_own_names(self):
        a, b = self.open(), self.open()
        self.assertEqual(a, b)   # one path, one worker
        other = self.open(os.path.join(self.dir, 'unrelated.i64'))   # someone else's open moves "current"
        self.assertEqual(self.server.current, other)
        # Without instance_id a call lands on the current database: the hazard.
        self.assertEqual(self.server.execute(lambda: rl.store()), None)
        run = self.server.execute
        self.assertEqual(run(lambda: rl.name(F1, 'Thing::One', agent='A'), a)['name'], 'Thing::One')
        self.assertEqual(run(lambda: rl.name(F2, 'Thing::Two', agent='B'), b)['name'], 'Thing::Two')
        clash = run(lambda: rl.name(F1, 'Thing::Uno', agent='B'), b)
        self.assertEqual(clash['conflict']['kept'], 'Thing::One')
        self.assertEqual(clash['conflict']['by'], 'A')
        self.assertEqual(run(lambda: rl.name(F1, 'Thing::First', agent='A'), a)['name'], 'Thing::First')  # its own
        run(lambda: rl.name(F1, 'Thing::First', agent='B'), b)   # the same name: A stays its giver
        self.assertEqual(run(lambda: rl.database.namers()[F1], b), 'A')
        shared = self.server.instances[a]
        self.assertEqual(shared.names[F1][0], 'Thing::First')
        self.assertIn('B would name this Thing::Uno', shared.comments[F1])
        self.assertEqual(self.server.instances[other].names, {})
        self.assertGreaterEqual(shared.saves, 4)   # every change saved to disk

        out_b = self.finish(b, 'B')
        self.assertEqual((out_b['exported'], out_b['written'], out_b['path']), (1, 1, self.host))
        out_a = self.finish(a, 'A')
        self.assertEqual(out_a['exported'], 1)
        names = {(row['name'], row['timestamp']) for row in self.host_rows()}
        self.assertEqual(names, {('OtherBuild', 6), ('Thing::Two', 7), ('Thing::First', 7)})
        self.assertNotIn('Thing::Uno', {row['name'] for row in self.host_rows()})

    def test_a_failed_signature_is_reported_not_written(self):
        instance = self.open()
        self.server.execute(lambda: rl.name(F1, 'Short', agent='A'), instance)
        out = self.finish(instance, 'A')
        self.assertEqual((out['exported'], out['written'], out['unsigned_rows']), (1, 0, ['Short: no unique bytes']))
        self.assertEqual([row['name'] for row in self.host_rows()], ['OtherBuild'])

    def test_a_busy_labels_file_leaves_the_signed_names_pending(self):
        instance = self.open()
        self.server.execute(lambda: rl.name(F1, 'Thing::One', agent='A'), instance)
        with held(ida_store.labels_lock(self.host, os.path.dirname(self.folder))):
            out = self.finish(instance, 'A')
        self.assertEqual(out['written'], 0)
        self.assertIn('not written', out['why'])
        self.assertEqual([json.loads(line)['name'] for line in open(out['pending'])], ['Thing::One'])
        self.assertEqual([row['name'] for row in self.host_rows()], ['OtherBuild'])

    def test_fetch_copies_each_save_into_the_store_or_privately_when_busy(self):
        instance = self.open()
        out = self.server.execute(lambda: rl.fetch(F2, depth=0, python=self.python, agent='A'), instance)
        self.assertEqual((out['stored'], out['notices']), (1, []))
        self.assertEqual(os.listdir(os.path.join(self.folder, 'saves')), ['0000-A-fetch_0.jsonl'])
        self.assertEqual(ida_store.read_manifest(self.folder)['saves'], 1)
        log = [json.loads(line) for line in open(os.environ['FAKE_LOG'])]
        sent = json.loads(log[-1][log[-1].index('--json') + 1])
        self.assertEqual(sent['save']['labels'], self.host)   # the store's host labels name the save
        self.assertIn('test-pref', log[-1])                  # the store's prefix
        with held(ida_store.store_lock(self.folder)):
            busy = self.server.execute(lambda: rl.fetch(F3, depth=0, python=self.python), instance)
        self.assertEqual(busy['stored'], 0)
        self.assertIn('kept privately', busy['notices'][0])
        self.assertEqual(self.loaded, [[F2], [F3]])   # the database has both all the same

    def test_fresh_contributes_nothing_back(self):
        fresh = self.store(mode='fresh', labels=[self.host])   # seeded fresh: named from the host, private
        instance = self.open(os.path.join(fresh, ida_store.DATABASE))
        self.server.execute(lambda: rl.name(F1, 'Thing::One', agent='A'), instance)
        out = self.finish(instance, 'A')
        self.assertEqual(out['path'], os.path.join(fresh, 'names.jsonl'))
        self.assertEqual([row['name'] for row in self.host_rows()], ['OtherBuild'])
        cold = self.store(mode='fresh')
        cold_instance = self.open(os.path.join(cold, ida_store.DATABASE))
        self.server.execute(lambda: rl.fetch(F2, depth=0, python=self.python), cold_instance)
        log = [json.loads(line) for line in open(os.environ['FAKE_LOG'])]
        self.assertFalse(any(token.startswith('save.labels') for token in log[-1]))   # cold: no names
        self.assertEqual(ida_store.read_manifest(self.folder).get('saves'), None)   # the shared store untouched

    def test_the_binding_lives_in_each_database(self):
        project = os.path.join(self.dir, 'project')
        os.makedirs(os.path.join(project, '.reagentlive', 'venvs', 'v', 'Scripts'))
        python = os.path.join(project, '.reagentlive', 'venvs', 'v', 'Scripts', 'python.exe')
        helper = os.path.join(self.dir, 'release', 'bin', 'reagentlive-code.exe')
        os.makedirs(os.path.dirname(helper))
        open(python, 'w').close()
        open(helper, 'w').close()
        json.dump({'python': python, 'runtime_dir': os.path.join(self.dir, 'release'), 'prefix': 'p'},
                  open(os.path.join(project, 'reagentlive.json'), 'w'))
        one, two = self.open(), self.open(os.path.join(self.dir, 'other.i64'))
        self.server.execute(lambda: rl.configure(project), one)
        self.assertEqual(self.server.execute(lambda: rl.client_python()['mode'], one), 'workspace')
        self.assertNotEqual(self.server.execute(lambda: rl.session._project(), two), os.path.abspath(project))
        self.assertIsNone(self.server.execute(lambda: rl.session._project(), two))


class NamePlan(unittest.TestCase):
    def test_another_agents_name_stays(self):
        self.assertEqual(rl.name_plan('A::x', True, 'A', 'A::x', 'B'), 'same')
        self.assertEqual(rl.name_plan('A::x', True, 'A', 'B::y', 'B'), 'conflict')
        self.assertEqual(rl.name_plan('A::x', True, 'B', 'B::y', 'B'), 'name')
        self.assertEqual(rl.name_plan('A::x', True, None, 'B::y', 'B'), 'conflict')   # a person's name
        self.assertEqual(rl.name_plan('A::x', True, 'B', 'B::y', None), 'conflict')   # no agent=: never overwrites
        self.assertEqual(rl.name_plan('fn_1000', False, None, 'B::y', 'B'), 'name')   # a file's name

    def test_why_untyped_only_for_a_method(self):
        self.assertIsNone(rl.untyped_why('sub_helper', []))
        self.assertIsNone(rl.untyped_why('Some_Thing', []))   # Class_Method only when a type matched
        self.assertIn('A::B: no local struct type', rl.untyped_why('A::B::run', []))
        self.assertEqual(rl.untyped_why('A::run', ['A::run: no first argument']), 'A::run: no first argument')
        self.assertEqual(rl.name_plan('', False, None, 'B::y', None), 'name')


class SetupCheck(unittest.TestCase):
    def test_the_store_module_is_reached_from_the_checkout(self):
        import ida_setup

        self.assertIs(ida_setup.store_check(sys.executable), True)
        missing = types.SimpleNamespace(SOURCE=os.path.join(tempfile.gettempdir(), 'no-such-checkout'))
        with mock.patch.object(ida_setup, '_ask', return_value=None):
            self.assertIn('cannot import reagentlive.ida_store', ida_setup.store_check(sys.executable, missing))


if __name__ == '__main__':
    unittest.main()
