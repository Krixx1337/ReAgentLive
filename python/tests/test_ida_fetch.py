"""The IDA loader's fetch/finish over ReAgentLive: target resolution, result parsing,
direct in-process client calls, and subprocess CLI fallback, with the IDA steps stubbed."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import fake_ida
import fetch_timing
import ida_setup
import reagentlive_ida as rl

# A CLI stand-in: accepts `tool <name> --prefix ... --log '' ... --json ARGS`,
# logs argv, writes a synthetic save file for `disasm`, and prints one JSON document.
FAKE_CLI = r'''
import json, os, sys
argv = sys.argv[1:]
verb = argv[1]
with open(os.environ['FAKE_LOG'], 'a') as log:
    log.write(json.dumps(argv) + '\n')
args = json.loads(argv[argv.index('--json') + 1])
pairs = {k: v for k, v in args.items() if k != 'save'}
pairs.update({'save.' + k: v for k, v in args.get('save', {}).items()})
if verb == 'labels_sign':
    # As the signer: each user row signed in place, but 'Short' (too few unique bytes) marked failed.
    out_lines, rows = [], []
    for line in open(pairs['file'], encoding='utf-8').read().splitlines():
        row = json.loads(line)
        if row['name'] == 'Short':
            row['sig_failed'] = {'timestamp': row['timestamp'], 'reason': 'no unique bytes'}
            rows.append({'name': row['name'], 'kind': 'user', 'rva': row['rva'], 'status': 'unsigned',
                         'reason': 'no unique bytes'})
        else:
            row['sig'] = {'pattern': 'c3'}
            rows.append({'name': row['name'], 'kind': 'user', 'rva': row['rva'], 'status': 'signed'})
        out_lines.append(json.dumps(row, sort_keys=True))
    open(pairs['file'], 'w', encoding='utf-8').write('\n'.join(out_lines) + '\n')
    signed = sum(row['status'] == 'signed' for row in rows)
    print(json.dumps({'path': pairs['file'], 'signed': signed, 'unsigned': len(rows) - signed, 'skipped': 0,
                      'failed_before': 0, 'rows': rows}))
    sys.exit(0)
if os.environ.get('REFUSE') and pairs.get('addr') == '0x140002000':
    print(json.dumps({'error': {'kind': 'runtime', 'message': 'nothing to save'}}))
    sys.exit(1)
start = int(pairs['addr'], 16)
has_callees = 'save.callees' in pairs
starts = [start] + ([start + 0x100] if has_callees else [])
with open(pairs['save.file'], 'w') as out:
    for at in starts:
        out.write(json.dumps({'row': 'function', 'module': 'Game.exe', 'module_size': 4096, 'timestamp': 7,
                              'base': '0x140000000', 'start': hex(at), 'end': hex(at + 1)}) + '\n')
    for at in starts:
        out.write(json.dumps({'row': 'code', 'address': hex(at), 'rva': hex(at - 0x140000000), 'bytes': 'c3'}) + '\n')
result = {'address': hex(start), 'saved': pairs['save.file'], 'saved_rows': len(starts)}
if has_callees:
    result['functions'] = [{'start': hex(at), 'end': hex(at + 1), 'rows': 1, 'depth': i} for i, at in enumerate(starts)]
    result['skipped'] = [{'address': hex(start + 0x200), 'why': 'depth'}]
print(json.dumps({'notices': ['snapshot reused'], **result}))
'''


class Calls(unittest.TestCase):
    def test_one_save_per_address_with_the_depth_and_optional_labels(self):
        calls, paths = rl.fetch_calls([0x140001000, '140002000'], 'dir', depth=2, labels='names.jsonl')
        self.assertEqual(len(paths), 2)
        self.assertEqual(calls[0], {'verb': 'disasm', 'args': {
            'addr': '0x140001000', 'whole': True,
            'save': {'file': paths[0], 'callees': 2, 'labels': 'names.jsonl'}}})
        self.assertEqual(calls[1]['args']['addr'], '0x140002000')
        alone, _ = rl.fetch_calls('0x140001000', 'dir', callees=False)
        self.assertNotIn('callees', alone[0]['args']['save'])
        zero, _ = rl.fetch_calls('0x140001000', 'dir', depth=0)
        self.assertNotIn('callees', zero[0]['args']['save'])
        with self.assertRaises(ValueError):
            rl.fetch_calls(['nowhere'], 'dir')

    def test_result_unwraps_and_raises_refusal_with_error_attached(self):
        self.assertEqual(rl.parse_result('{"notices":["hi"],"saved":"a"}', 'disasm'), {'saved': 'a'})
        self.assertEqual(rl.parse_result('{"status":"ok","result":{"saved":"b"}}', 'disasm'), {'saved': 'b'})
        self.assertEqual(rl.parse_result('noise\n{"saved":"c"}\n', 'disasm'), {'saved': 'c'})
        with self.assertRaises(rl.FetchError) as caught:
            rl.parse_result('{"error":{"kind":"runtime","message":"no"}}', 'disasm')
        self.assertEqual(caught.exception.refusal, {'kind': 'runtime', 'message': 'no'})
        with self.assertRaises(rl.FetchError):
            rl.parse_result('', 'disasm')

    def test_resolve_target_precedence(self):
        saved_prefix = os.environ.pop('REAGENTLIVE_PREFIX', None)
        saved_pid = os.environ.pop('REAGENTLIVE_PID', None)
        try:
            self.assertEqual(rl.resolve_target(), ('reagentlive', None))
            recorded = {'prefix': 'rec-pref', 'pid': 123}
            self.assertEqual(rl.resolve_target(recorded=recorded), ('rec-pref', 123))
            os.environ['REAGENTLIVE_PREFIX'] = 'env-pref'
            os.environ['REAGENTLIVE_PID'] = '456'
            self.assertEqual(rl.resolve_target(recorded=recorded), ('env-pref', 456))
            self.assertEqual(rl.resolve_target(prefix='arg-pref', pid=789, recorded=recorded), ('arg-pref', 789))
            with self.assertRaises(ValueError):
                rl.resolve_target(pid='not-a-pid')
        finally:
            os.environ.pop('REAGENTLIVE_PREFIX', None)
            os.environ.pop('REAGENTLIVE_PID', None)
            if saved_prefix is not None:
                os.environ['REAGENTLIVE_PREFIX'] = saved_prefix
            if saved_pid is not None:
                os.environ['REAGENTLIVE_PID'] = saved_pid


class Fetch(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        script = os.path.join(self.dir, 'fake_cli.py')
        with open(script, 'w') as handle:
            handle.write(FAKE_CLI)
        self.command = [sys.executable, '-I', script]
        self.log = os.path.join(self.dir, 'log')
        os.environ['FAKE_LOG'] = self.log
        os.environ.pop('REFUSE', None)
        self.added, self.decompiled = [], []
        self.saved = (rl.session.add_saved, rl.session.decompile_to)

        def add_saved(path):
            with open(path) as handle:
                plan = rl.parse(handle.read().splitlines())
            self.added.append([start for start, _ in plan['functions']])
            return {'added': [f'{start:#x}-{start + 1:#x}' for start, _ in plan['functions']], 'joined': [], 'cut': [],
                    'stubs_replaced': [], 'types': 1, 'types_failed': [], 'this_typed': 1, 'this_skipped': []}

        def decompile_to(targets, out_dir, grep=None):
            self.decompiled.append((targets, out_dir, grep))
            return [{'address': hex(t), 'path': os.path.join(out_dir, f'fn_{t:x}.c')} for t in targets]

        rl.session.add_saved, rl.session.decompile_to = add_saved, decompile_to

    def tearDown(self):
        rl.session.add_saved, rl.session.decompile_to = self.saved
        os.environ.pop('REFUSE', None)
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_addresses_to_a_loaded_and_decompiled_summary_via_subprocess(self):
        out = rl.fetch([0x140001000, '0x140002000'], depth=2, decompile_dir='out', grep='this',
                       prefix='custom', pid=42, python=self.command)
        with open(self.log) as handle:
            lines = [json.loads(line) for line in handle.read().splitlines()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0][:7], ['tool', 'disasm', '--prefix', 'custom', '--log', '', '--pid'])
        self.assertIn('42', lines[0])
        sent = json.loads(lines[0][lines[0].index('--json') + 1])
        self.assertEqual((sent['whole'], sent['save']['callees'], sent['max_chars']), (True, 2, 0))
        self.assertEqual(self.added, [[0x140001000, 0x140001100], [0x140002000, 0x140002100]])
        self.assertEqual(out['functions'], ['0x140001000', '0x140001100', '0x140002000', '0x140002100'])
        self.assertEqual(out['counts']['skipped'], 2)
        self.assertEqual(out['types'], 2)
        self.assertEqual(out['this_typed'], 2)
        self.assertEqual(out['counts']['added'], 4)
        self.assertNotIn('added', out)   # compact by default: counts, the lists only with full
        self.assertEqual(out['client'], {'mode': 'subprocess', 'python': sys.executable})
        self.assertEqual(self.decompiled, [([0x140001000, 0x140001100, 0x140002000, 0x140002100], 'out', 'this')])
        self.assertEqual(set(out['seconds']), {'client', 'load', 'decompile'})

    def test_direct_in_process_client_shares_one_session(self):
        events = []

        class FakeClient:
            def __init__(self, prefix, pid):
                events.append(('client', prefix, pid))

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                events.append(('client_exit',))

        class FakeCodeTools:
            def __init__(self, client):
                events.append(('code_init',))

            async def call(self, verb, args, *, timeout=None, max_chars=None):
                events.append(('call', verb, args['addr'], max_chars))
                start = int(args['addr'], 16)
                with open(args['save']['file'], 'w') as out:
                    out.write(json.dumps({'row': 'function', 'module': 'Game.exe', 'module_size': 4096, 'timestamp': 7,
                                          'base': '0x140000000', 'start': hex(start), 'end': hex(start + 1)}) + '\n')
                    out.write(json.dumps({'row': 'code', 'address': hex(start),
                                          'rva': hex(start - 0x140000000), 'bytes': 'c3'}) + '\n')
                return types.SimpleNamespace(text=json.dumps({'address': hex(start), 'saved': args['save']['file']}))

            async def close(self):
                events.append(('code_close',))

        saved_env = os.environ.pop('REAGENTLIVE_PYTHON', None)
        try:
            with mock.patch.object(rl.session, '_import_client', return_value=(FakeClient, FakeCodeTools)), \
                    mock.patch.object(rl.session, '_recorded_or_none', return_value={'prefix': 'rec-p'}):
                out = rl.fetch([0x140001000, 0x140002000], depth=0)
            self.assertEqual(out['functions'], ['0x140001000', '0x140002000'])
            self.assertEqual(events, [
                ('client', 'rec-p', None), ('code_init',),
                ('call', 'disasm', '0x140001000', 0), ('call', 'disasm', '0x140002000', 0),
                ('code_close',), ('client_exit',),
            ])
        finally:
            if saved_env is not None:
                os.environ['REAGENTLIVE_PYTHON'] = saved_env

    def test_without_callees_one_function_each_and_no_decompile(self):
        out = rl.fetch(0x140001000, callees=False, python=self.command, full=True)
        self.assertEqual(out['functions'], ['0x140001000'])
        self.assertEqual(len(out['added']), 1)
        self.assertEqual(out['counts']['added'], 1)
        self.assertNotIn('decompiled', out)
        self.assertEqual(self.decompiled, [])

    def test_depth_bounds(self):
        out = rl.fetch(0x140001000, depth=0, python=self.command)
        self.assertEqual(out['functions'], ['0x140001000'])
        with self.assertRaises(ValueError):
            rl.fetch(0x140001000, depth=-1, python=self.command)
        with self.assertRaises(ValueError):
            rl.fetch(0x140001000, depth=4, python=self.command)

    def test_a_refusal_raises_before_anything_loads(self):
        os.environ['REFUSE'] = '1'
        with self.assertRaises(rl.FetchError) as caught:
            rl.fetch([0x140001000, 0x140002000], python=self.command)
        self.assertEqual(caught.exception.refusal, {'kind': 'runtime', 'message': 'nothing to save'})
        self.assertEqual(self.added, [])

    def test_bad_python_executable_raises_fetch_error(self):
        with self.assertRaises(rl.FetchError):
            rl.fetch(0x140001000, python=os.path.join(self.dir, 'no-such-python.exe'))


class ClientPython(unittest.TestCase):
    """Which interpreter fetch runs the client in, proved by a dry run, with a clean environment."""

    def setUp(self):
        self.addCleanup(rl.session._CHECKED.clear)
        rl.session._CHECKED.clear()

    def test_clean_env_drops_every_python_variable(self):
        with mock.patch.dict(os.environ, {'PYTHONHOME': 'C:/ida/python313', 'PYTHONPATH': 'x', 'KEEP': '1'}):
            env = rl.client.clean_env({'REAGENTLIVE_CODE': 'h'})
        self.assertNotIn('PYTHONHOME', env)
        self.assertNotIn('PYTHONPATH', env)
        self.assertEqual((env['KEEP'], env['REAGENTLIVE_CODE'], env['PYTHONIOENCODING']), ('1', 'h', 'utf-8'))

    def test_this_python_runs_the_checkout_client_through_the_bootstrap(self):
        # The test Python has msgpack (the suite needs it) and the checkout's client, not an installed one
        # under -I with PYTHON* stripped: resolve proves it and gives the bootstrap command, no PYTHONPATH.
        with mock.patch.dict(os.environ, {'PYTHONHOME': os.path.join(self_dir(), 'no-such-home')}):
            found = rl.client.resolve(sys.executable)
        self.assertNotIn('error', found, found)
        self.assertEqual(found['command'][:4], [sys.executable, '-E', '-P', '-c'] if found['source'] else
                         [sys.executable, '-E', '-P', '-m'])
        self.assertIn('msgpack', found['checked'])

    def test_an_interpreter_without_msgpack_is_refused_with_why(self):
        with mock.patch.object(rl.client, 'probe', return_value={'error': "No module named 'msgpack'"}):
            with self.assertRaisesRegex(rl.FetchError, 'msgpack'):
                rl.session.client_python(python='C:/py/python.exe')

    def test_without_a_choice_ida_python_then_the_first_that_works(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('REAGENTLIVE_PYTHON', None)
            with mock.patch.object(rl.session, '_direct_ready', return_value=True):
                self.assertEqual(rl.session.client_python()['mode'], 'direct')
            found = {'python': 'C:/py314/python.exe', 'command': ['C:/py314/python.exe', '-I', '-c', 'boot'],
                     'source': 'src', 'checked': {}}
            with mock.patch.object(rl.session, '_direct_ready', return_value=False),                     mock.patch.object(rl.session.client, 'find', return_value=found) as find:
                how = rl.session.client_python()
                rl.session.client_python()
            self.assertEqual((how['mode'], how['command']), ('subprocess', found['command']))
            self.assertEqual(find.call_count, 1)   # kept for the session
            rl.session._CHECKED.clear()
            with mock.patch.object(rl.session, '_direct_ready', return_value=False),                     mock.patch.object(rl.session.client, 'find', return_value=None):
                with self.assertRaisesRegex(rl.FetchError, 'ida_setup.py --install'):
                    rl.session.client_python()


def self_dir():
    return os.path.dirname(os.path.abspath(__file__))


class WorkspaceRuntime(unittest.TestCase):
    def setUp(self):
        self.database = self.enterContext(fake_ida.Database('bound.i64').active())
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(rl.configure, None)
        self.root = Path(directory.name)
        self.project = self.root / 'workspace'
        self.record = self.project / 'reagentlive.json'

    def release(self, version, prefix=None):
        python = self.project / '.reagentlive' / 'venvs' / version / 'Scripts' / 'python.exe'
        runtime = self.root / f'release-{version}'
        helper = runtime / 'bin' / 'reagentlive-code.exe'
        for file in (python, helper):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        self.record.write_text(json.dumps({'python': str(python), 'runtime_dir': str(runtime),
                                           'prefix': prefix or f'ue-{version}'}),
                               encoding='utf-8')
        return python, helper

    def test_bound_cli_routes_both_core_and_unreal_prefixes(self):
        calls, _ = rl.fetch_calls(0x140001000, 'test')
        answer = types.SimpleNamespace(stdout='{"saved":"file"}', stderr='')
        python, helper = self.release('core-rel', prefix='reagentlive')
        rl.configure(self.project)
        with mock.patch.object(rl.session.subprocess, 'run', return_value=answer) as run:
            self.assertEqual(rl.run_calls(calls), [{'saved': 'file'}])
            self.assertEqual(run.call_args.args[0][:8],
                             [str(python), '-I', '-m', 'reagentlive', 'tool', 'disasm', '--prefix', 'reagentlive'])
            self.assertEqual(run.call_args.kwargs['env']['REAGENTLIVE_CODE'], str(helper))

            python, helper = self.release('unreal-rel', prefix='reagentlive-ue')
            self.assertEqual(rl.run_calls(calls), [{'saved': 'file'}])
            self.assertEqual(run.call_args.args[0][:8],
                             [str(python), '-I', '-m', 'reagentlive', 'tool', 'disasm', '--prefix', 'reagentlive-ue'])
            self.assertEqual(run.call_args.kwargs['env']['REAGENTLIVE_CODE'], str(helper))

    def test_bound_cli_is_isolated_and_follows_workspace_updates(self):
        python, helper = self.release('first')
        rl.configure(self.project)
        calls, _ = rl.fetch_calls(0x140001000, 'test')
        answer = types.SimpleNamespace(stdout='{"saved":"file"}', stderr='')
        with mock.patch.dict(os.environ, {'REAGENTLIVE_PYTHON': 'old-python', 'REAGENTLIVE_PREFIX': 'old-prefix',
                                          'REAGENTLIVE_CODE': 'old-helper', 'PYTHONPATH': 'old-source'}), \
                mock.patch.object(rl.session.subprocess, 'run', return_value=answer) as run:
            self.assertEqual(rl.run_calls(calls, pid=42, recorded={'python': 'recorded'}), [{'saved': 'file'}])
            args = run.call_args.args[0]
            self.assertEqual(args[:8], [str(python), '-I', '-m', 'reagentlive', 'tool', 'disasm', '--prefix', 'ue-first'])
            self.assertEqual(args[args.index('--pid') + 1], '42')
            self.assertEqual(run.call_args.kwargs['env']['REAGENTLIVE_CODE'], str(helper))

            python, helper = self.release('second')
            rl.run_calls(calls)
            self.assertEqual(run.call_args.args[0][:8],
                             [str(python), '-I', '-m', 'reagentlive', 'tool', 'disasm', '--prefix', 'ue-second'])
            self.assertEqual(run.call_args.kwargs['env']['REAGENTLIVE_CODE'], str(helper))
            with self.assertRaisesRegex(rl.FetchError, 'configure\\(None\\)'):
                rl.run_calls(calls, python='override')
            self.assertNotIn('PYTHONPATH', run.call_args.kwargs['env'])
            rl.configure(None)
            checked = {'python': 'old-python', 'command': ['old-python', '-E', '-P', '-m', 'reagentlive'], 'source': None}
            with mock.patch.object(rl.session.client, 'resolve', return_value=checked):
                rl.run_calls(calls, prefix='other')
            self.assertEqual(run.call_args.args[0][:9],
                             ['old-python', '-E', '-P', '-m', 'reagentlive', 'tool', 'disasm', '--prefix', 'other'])
            self.assertNotIn('PYTHONPATH', run.call_args.kwargs['env'])

    def test_bound_runtime_disappearance_fails_instead_of_falling_back(self):
        _, helper = self.release('first')
        rl.configure(self.project)
        helper.unlink()
        with mock.patch.object(rl.session.subprocess, 'run') as run:
            with self.assertRaisesRegex(rl.FetchError, 'bin/reagentlive-code.exe'):
                rl.run_calls([])
            run.assert_not_called()


BUILD = {'module': 'Game.exe', 'module_size': 4096, 'timestamp': 7, 'base': 0x140000000}


class NameTest(unittest.TestCase):
    """name: the function named as yours, then `this` typed, over a stand-in database."""

    def test_names_then_types_this_or_says_why_not(self):
        calls = []
        typed = {'typed': 1, 'skipped': [], 'left': [], 'bodies': []}
        db = fake_ida.Database('one.i64', BUILD, functions=[0x140001200, 0x140001300, 0x140001400])
        db.names[0x140001300] = ('Other::Name', fake_ida.USER)
        with db.active(), mock.patch.object(rl.session, '_type_this', lambda pairs: calls.append(pairs) or typed):
            self.assertEqual(rl.name('0x140001234', 'Thing::Tick'),
                             {'address': '0x140001200', 'name': 'Thing::Tick', 'typed': True})
            self.assertEqual(calls, [[(0x140001200, 'Thing::Tick')]])
            self.assertEqual(db.saves, 1)   # saved to disk after the change
            typed.update(typed=0)
            self.assertIn('no local struct type', rl.name(0x140001200, 'Thing::Tick')['why'])
            typed.update(left=[(0x140001200, 'Thing::Tick')])
            self.assertEqual(rl.name(0x140001200, 'Thing::Tick')['why'], 'Thing::Tick: no decompiler')
            self.assertEqual(rl.name(0x140001200, 'Thing::Other')['conflict']['kept'], 'Thing::Tick')  # no agent=
            with self.assertRaises(ValueError):   # taken at another address
                rl.name(0x140001400, 'Other::Name')
            with self.assertRaises(ValueError):
                rl.name('nowhere', 'Thing::Tick')


class StartAndFinish(unittest.TestCase):
    """workspace and finish over recorded metadata and a stand-in labels-sign, over a stand-in database."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        script = os.path.join(self.dir, 'fake_cli.py')
        with open(script, 'w') as handle:
            handle.write(FAKE_CLI)
        os.environ['FAKE_LOG'] = os.path.join(self.dir, 'log')
        self.names = os.path.join(self.dir, 'names.jsonl')
        self.recorded = {'prefix': 'test-pref', 'python': [sys.executable, '-I', script],
                         'labels': 'derived.labels.jsonl', 'names': self.names}
        self.calls = []
        self.saved = (rl.session.recorded_console, rl.session.import_labels)
        rl.session.recorded_console = lambda: self.recorded

        def import_labels(files):
            self.calls.append(('import', files))
            return {'named': 3, 'commented': 0, 'outside': 9, 'already': 0, 'rows': 12, 'cancelled': False}

        rl.session.import_labels = import_labels
        self.db = fake_ida.Database(os.path.join(self.dir, 'loose.i64'), BUILD)
        self.enterContext(self.db.active())

    def tearDown(self):
        rl.session.recorded_console, rl.session.import_labels = self.saved
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_workspace_imports_the_recorded_labels_files(self):
        out = rl.workspace()
        self.assertEqual(self.calls, [('import', ['derived.labels.jsonl', self.names])])
        self.assertEqual(out['named'], 3)
        self.assertEqual(out['prefix'], 'test-pref')
        self.assertEqual(out['files'], ['derived.labels.jsonl', self.names])
        self.assertEqual(rl.workspace_files({'labels': 'a', 'names': 'a'}), ['a'])
        self.recorded = None
        with self.assertRaises(ValueError):
            rl.workspace()
        rl.workspace('mine.jsonl')
        self.assertEqual(self.calls[-1], ('import', ['mine.jsonl']))

    def test_finish_signs_privately_and_writes_only_the_signed_names(self):
        self.db.names[0x140000010] = ('Mine', fake_ida.USER)
        self.db.names[0x140000020] = ('Short', fake_ida.USER)
        self.db.names[0x140000030] = ('FromFile', fake_ida.AUTO)   # a file's name: never exported
        with contextlib.redirect_stdout(io.StringIO()):
            out = rl.finish()
        self.assertEqual(out['exported'], 2)
        self.assertEqual((out['signed'], out['unsigned'], out['written'], out['path']), (1, 1, 1, self.names))
        self.assertEqual(out['unsigned_rows'], ['Short: no unique bytes'])
        with open(self.names, encoding='utf-8') as handle:
            rows = [json.loads(line) for line in handle]
        self.assertEqual([(row['name'], 'sig' in row) for row in rows], [('Mine', True)])


    def test_the_loaders_argv_parses_with_the_real_cli_and_tool_schemas(self):
        """The stand-in CLI shares the loader's assumptions: feed what the loader really sends (labels_sign from
        finish, disasm from a fetch) to the real parser and the read-only server's schemas."""
        from reagentlive.cli import parser, tool_args
        from reagentlive.mcp.server import check_arguments, tool_list
        self.db.names[0x140000010] = ('Mine', fake_ida.USER)
        with contextlib.redirect_stdout(io.StringIO()):
            rl.finish()
        calls, _ = rl.fetch_calls([0x140001000], self.dir, depth=1, labels=self.names)
        rl.session._run_subprocess(self.recorded['python'], calls, prefix='test-pref', pid=42, timeout=5)
        with open(os.environ['FAKE_LOG'], encoding='utf-8') as handle:
            sent = [json.loads(line) for line in handle]
        self.assertEqual([argv[1] for argv in sent], ['labels_sign', 'disasm'])
        schemas = {tool.name: tool.input_schema for tool in tool_list(True)}
        for argv in sent:
            args = parser().parse_args(argv)
            self.assertEqual((args.command, args.prefix, args.log), ('tool', 'test-pref', ''))
            self.assertIn(args.name, schemas)
            arguments = tool_args(args.pairs, args.arguments, schemas[args.name])
            self.assertIsNone(check_arguments(schemas[args.name], arguments), argv)

class Timing(unittest.TestCase):
    def test_opens_counts_the_databases_an_ida_session_opened(self):
        events = [
            {'ts': '2026-01-01T00:00', 'event': 'tool_call', 'tool': 'open_database', 'call_id': 'a', 'input': {'path': 'one.json'}},
            {'ts': '2026-01-01T00:01', 'event': 'tool_result', 'tool': 'open_database', 'call_id': 'a', 'duration_ms': 1500},
            {'ts': '2026-01-02T00:00', 'event': 'tool_call', 'tool': 'open_database', 'call_id': 'b', 'input': {'path': 'two.json'}},
            {'ts': '2026-01-02T00:01', 'event': 'tool_result', 'tool': 'open_database', 'call_id': 'b', 'duration_ms': 500},
            {'ts': '2026-01-02T00:02', 'event': 'tool_result', 'tool': 'execute_python', 'call_id': 'c'},
        ]
        lines = [json.dumps(event) for event in events] + ['not json']
        self.assertEqual(fetch_timing.opens(lines), {'opened': 2, 'seconds': 2.0, 'paths': ['one.json', 'two.json']})
        self.assertEqual(fetch_timing.opens(lines, since='2026-01-02')['opened'], 1)


class SetupTest(unittest.TestCase):
    """ida/ida_setup.py: the stub and the package, current, stale or missing; install into a folder."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.package = os.path.dirname(os.path.abspath(rl.__file__))

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def write(self, name, text):
        with open(os.path.join(self.folder, name), 'w') as handle:
            handle.write(text)

    def test_states(self):
        check = ida_setup.check
        self.assertEqual(check(self.folder, self.package)['state'], 'missing')
        self.write('other.py', '# another loader' + chr(10))
        shutil.copyfile(ida_setup.STUB, os.path.join(self.folder, 'reagentlive_loader.py'))
        self.assertEqual(check(self.folder, None)['state'], 'missing')
        report = check(self.folder, self.package)
        self.assertEqual((report['state'], report['why']), ('current', []))
        self.assertEqual(len(report['installed']), 1)
        self.assertEqual(check(self.folder, self.folder)['state'], 'stale')
        self.write('reagentlive_ida.py', '"""ReAgentLive' + chr(39) + 's IDA side, one file' + chr(10))
        self.assertEqual(check(self.folder, self.package)['state'], 'stale')
        os.remove(os.path.join(self.folder, 'reagentlive_loader.py'))
        self.assertEqual(check(self.folder, self.package)['state'], 'missing')

    def test_an_older_stub_is_told_from_an_edited_one(self):
        self.assertIn(ida_setup.body_digest(ida_setup.STUB), ida_setup.SHIPPED)   # add each new stub's digest
        with open(ida_setup.STUB, 'rb') as handle:
            text = handle.read().replace(b'\r\n', b'\n')
        path = os.path.join(self.folder, 'reagentlive_loader.py')
        with open(path, 'wb') as handle:
            handle.write(text + b'# mine\n')
        report = ida_setup.check(self.folder, self.package)
        self.assertEqual((report['state'], report['installed'][0]['edited']), ('stale', True))
        self.assertTrue(any('edited by hand' in why for why in report['why']))
        with mock.patch.object(ida_setup, 'SHIPPED', ida_setup.SHIPPED | {ida_setup.body_digest(path)}):
            report = ida_setup.check(self.folder, self.package)
        self.assertEqual(report['installed'][0]['edited'], False)
        self.assertFalse(any('edited' in why for why in report['why']))

    def test_install_writes_the_stub_and_removes_the_old_loader(self):
        self.write('reagentlive_ida.py', '"""ReAgentLive' + chr(39) + 's IDA side, one file' + chr(10))
        site = os.path.join(self.folder, 'site-packages')
        os.makedirs(site)
        loaders = os.path.join(self.folder)
        with mock.patch.object(ida_setup, 'site_packages', return_value=site):
            done = ida_setup.install(loaders, 'python')
        self.assertEqual(done['removed'], [os.path.join(loaders, 'reagentlive_ida.py')])
        with open(done['path_file']) as handle:
            self.assertEqual(handle.read().strip(), ida_setup.REPO_IDA)
        self.assertEqual(ida_setup.check(loaders, self.package)['state'], 'current')
