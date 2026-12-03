"""The `bytecode` tool over the fake agent: the bytecode script, the decode here, the
operand script and the rendered statements, without a live target."""
import asyncio
import json

from conftest import error_of, result_of
from fake_agent import Error
from test_kismet import (Alive, Bytes, GetSpeed, Graph, Greater, Limit, Print, Result, Speed, Vehicle, Wide)
from reagentlive.client import Client
from reagentlive.log import CallLog
from reagentlive.ue.kismet import cast, ex
from reagentlive.ue.verbs import BYTECODE_SCRIPT, NAMES_SCRIPT, _bytecode, bytecode, bytecode_schema
from reagentlive.verbs import Tools

# The fake scripts a run of files by its last file's text: the two scripts the tool runs.
with open(BYTECODE_SCRIPT, encoding='utf-8') as handle:
    SCRIPT_CHUNK = handle.read()
with open(NAMES_SCRIPT, encoding='utf-8') as handle:
    SYMBOLS_CHUNK = handle.read()

FN = {'ref': [12, 0, 0x7ff600001000], 'kind': 'ue', 'class': 'Function'}
GRAPH = {'ref': [13, 0, Graph], 'kind': 'ue', 'class': 'Function'}
GREATER = {'ref': [40, 0, Greater], 'kind': 'ue', 'class': 'Function'}
KNOWN_PROPERTIES = {Speed: ('Speed', 'FloatProperty'), Wide: ('SpeedDouble', 'DoubleProperty'),
                    Limit: ('Limit', 'DoubleProperty'), Result: ('Faster', 'BoolProperty'),
                    Vehicle: ('Vehicle', 'ObjectProperty')}


def compare_code():
    b = Bytes()
    (b.op(ex.Let).ptr(Speed).local(Speed)
     .op(ex.Context).local(Vehicle).u32(14).ptr(Speed)
     .op(ex.VirtualFunction).name(GetSpeed).op(ex.EndFunctionParms))
    b.op(ex.Let).ptr(0).local(Wide).op(ex.Cast).op(cast.FloatToDouble).local(Speed)
    b.op(ex.LetBool).local(Result).op(ex.CallMath).ptr(Greater).local(Wide).local(Limit).op(ex.EndFunctionParms)
    b.op(ex.LetBool).local(Result).op(ex.NameConst).name(Alive)   # a name operand
    b.op(ex.EndOfScript)
    return bytes(b.b)


async def symbols(request, conn):
    """The operand chunk: names, objects and properties answered in the order asked, false where unknown."""
    fn, objects, properties, names = request.args
    known_objects = {Greater: {'name': 'Greater_DoubleDouble', 'owner': 'KismetMathLibrary', 'ref': GREATER}}
    known_names = {GetSpeed: 'GetSpeedKPH', Alive: 'State.Alive'}
    return {'objects': [known_objects.get(a, False) for a in objects],
            'properties': [dict(zip(('name', 'type'), KNOWN_PROPERTIES[a])) if a in KNOWN_PROPERTIES else False
                           for a in properties],
            'names': [known_names.get(i, False) for i in names]}


def run(fake, body):
    async def go():
        async with Client(fake.prefix, fake.pid, stall=5.0) as client:
            return await body(Tools(client, CallLog(path='', client='test')))
    return asyncio.run(go())


def value(answer):
    assert answer.ok, answer.text
    return result_of(answer.text)   # a status (spanned N ticks) comes off


def test_bytecode_decodes_the_bytecode_and_names_its_operands_in_one_more_call(fake):
    async def fetched(request, conn):
        return {'fn': FN, 'address': 0x7ff600001000, 'name': 'IsFaster', 'owner': 'Mine_C', 'code': compare_code()}
    fake.on(SCRIPT_CHUNK, fetched)
    fake.on(SYMBOLS_CHUNK, symbols)
    answer = run(fake, lambda tools: bytecode(tools, 'Mine_C', 'IsFaster'))
    out = value(answer)
    assert out['function'] == 'Mine_C:IsFaster' and out['ref'] == 'ue:Function@0x7ff600001000#12'
    assert out['size'] == len(compare_code()) and 'stopped' not in out
    assert [row['text'] for row in out['statements']] == [
        'Speed = Vehicle.GetSpeedKPH()', 'SpeedDouble = double(Speed)', 'Faster = SpeedDouble > Limit',
        "Faster = 'State.Alive'", 'end']
    assert out['statements'][0] == {'offset': '+0x0', 'op': 'Let', 'text': 'Speed = Vehicle.GetSpeedKPH()'}
    assert out['functions'] == [{'name': 'KismetMathLibrary:Greater_DoubleDouble', 'ref': 'ue:Function@0x20000100#40'}]

    first, second = fake.requests
    assert first.args == ['Mine_C', 'IsFaster', True, True]
    assert second.args[0] == FN
    assert second.args[1:] == [[Greater], sorted({Speed, Wide, Limit, Result, Vehicle}), [GetSpeed, Alive]]
    assert answer.record['tool'] == 'bytecode' and answer.record['ok'] is True


def test_bytecode_takes_a_ref_text_entry_to_and_match(fake):
    async def fetched(request, conn):
        return {'fn': FN, 'address': 0x7ff600001000, 'name': 'IsFaster', 'owner': 'Mine_C', 'code': compare_code()}
    fake.on(SCRIPT_CHUNK, fetched)
    fake.on(SYMBOLS_CHUNK, symbols)
    code = compare_code()
    third = code.index(bytes([ex.LetBool]))

    async def body(tools):
        return (await bytecode(tools, 'ue:Function@0x7ff600001000#12', match='(SPEED)'),
                await bytecode(tools, '0x7ff600001000', entry=third),
                await bytecode(tools, FN, to=third),
                await bytecode(tools, FN, match='nothing like it'))
    matched, event, before, none = run(fake, body)
    assert fake.requests[0].args == [FN, None, True, True]     # the ref text arrives as its ref value
    assert fake.requests[2].args[0] == 0x7ff600001000          # hex text as the address
    assert fake.requests[2].args[3] is False                   # an event read asks for no event list
    assert [row['text'] for row in value(matched)['statements']] == ['SpeedDouble = double(Speed)']
    assert value(matched)['matched'] == '1 of 5 statements'
    assert value(none)['statements'] == [] and value(none)['matched'] == '0 of 5 statements'
    assert 'matched' not in value(event)
    assert [row['offset'] for row in value(event)['statements']] == [f'+0x{third:x}', f'+0x{code.rindex(0x14):x}',
                                                                     f'+0x{len(code) - 1:x}']
    assert [row['op'] for row in value(before)['statements']] == ['Let', 'Let']
    assert fake.requests[5].args[1] == []                      # no call before the comparison: no objects asked


def test_bytecode_entry_must_start_a_statement(fake):
    code = compare_code()
    third = code.index(bytes([ex.LetBool]))

    async def fetched(request, conn):
        return {'fn': FN, 'address': 0x7ff600001000, 'name': 'IsFaster', 'owner': 'Mine_C', 'code': code}
    fake.on(SCRIPT_CHUNK, fetched)
    fake.on(SYMBOLS_CHUNK, symbols)
    middle = third + 2   # inside the third statement's operands
    answer = run(fake, lambda tools: bytecode(tools, FN, entry=middle))
    assert not answer.ok
    assert f'entry +0x{middle:x} is not a statement start; nearest: +0x{third:x}, +0x' in answer.text
    assert len(fake.requests) == 1                             # refused before the operand call


def test_bytecode_entry_check_is_skipped_with_a_note_when_the_whole_script_stops_early(fake):
    code = compare_code()
    broken = code[:9] + bytes([0xFE]) + code[10:]              # an opcode no statement has, in the first statement

    async def fetched(request, conn):
        return {'fn': FN, 'address': 0x7ff600001000, 'name': 'IsFaster', 'owner': 'Mine_C', 'code': broken}
    fake.on(SCRIPT_CHUNK, fetched)
    fake.on(SYMBOLS_CHUNK, symbols)
    out = value(run(fake, lambda tools: bytecode(tools, FN, entry=len(code) - 1)))
    assert 'could not be checked as a statement start' in out['note']


def test_an_uber_graph_lists_the_events_entering_it(fake):
    graph = Bytes()
    graph.op(ex.ComputedJump).local(Speed)
    graph.op(ex.LetBool).local(Result).op(ex.True_)
    graph.op(ex.Return).op(ex.Nothing).op(ex.EndOfScript)

    def stub(offset):
        b = Bytes()
        b.op(ex.LocalFinalFunction).ptr(Graph).op(ex.IntConst).i32(offset).op(ex.EndFunctionParms)
        b.op(ex.Return).op(ex.Nothing).op(ex.EndOfScript)
        return bytes(b.b)

    async def fetched(request, conn):
        assert request.args[2] is True
        return {'fn': GRAPH, 'address': Graph, 'name': 'ExecuteUbergraph_Mine', 'owner': 'Mine_C', 'code': bytes(graph.b),
                'others': [{'name': 'Tick', 'code': stub(0x20)}, {'name': 'BeginPlay', 'code': stub(9)}]}
    fake.on(SCRIPT_CHUNK, fetched)
    fake.on(SYMBOLS_CHUNK, symbols)
    out = value(run(fake, lambda tools: bytecode(tools, GRAPH)))
    assert out['events'] == [{'offset': '+0x9', 'function': 'BeginPlay'}, {'offset': '+0x20', 'function': 'Tick'}]
    assert [row['text'] for row in out['statements']] == ['goto Speed', 'Faster = true', 'return', 'end']
    # With a match: only the matching statements, and only the events whose name matches.
    matched = value(run(fake, lambda tools: bytecode(tools, GRAPH, match='faster|TICK')))
    assert [row['text'] for row in matched['statements']] == ['Faster = true']
    assert matched['events'] == [{'offset': '+0x20', 'function': 'Tick'}]
    assert matched['matched'] == '1 of 4 statements'
    none = value(run(fake, lambda tools: bytecode(tools, GRAPH, match='return')))
    assert 'events' not in none and [row['text'] for row in none['statements']] == ['return']


def test_raw_native_unknown_opcodes_and_errors(fake):
    calls = {'code': b'\x0b\x08\x53', 'name': 'Odd'}

    async def fetched(request, conn):
        if request.args[0] == 'missing':
            return Error('runtime', 'bytecode: no function Nope on Mine_C')
        return {'fn': FN, 'address': 1, 'name': calls['name'], 'owner': 'Mine_C', 'code': calls['code']}
    fake.on(SCRIPT_CHUNK, fetched)
    fake.on(SYMBOLS_CHUNK, symbols)

    async def body(tools):
        stopped = await bytecode(tools, FN)
        raw = await bytecode(tools, FN, raw=True)
        calls['code'] = b''
        native = await bytecode(tools, FN)
        missing = await bytecode(tools, 'missing', 'Nope')
        return stopped, raw, native, missing
    stopped, raw, native, missing = run(fake, body)
    out = value(stopped)
    assert out['stopped'] == 'unknown 0x08 at +0x1' and [row['text'] for row in out['statements']] == ['nop']
    assert value(raw)['code'] == 'bin[3] 0b0853' and fake.requests[2].args[2] is False
    assert value(native) == {'function': 'Mine_C:Odd', 'ref': 'ue:Function@0x7ff600001000#12', 'size': 0,
                             'statements': [], 'stopped': 'no bytecode (a native function)'}
    assert not missing.ok and error_of(missing.text)['kind'] == 'runtime'
    assert error_of(missing.text)['message'].startswith('bytecode: no function Nope')
    # the raw read, the native function and the error never ask for symbols
    assert [request.last_file == SYMBOLS_CHUNK for request in fake.requests] == [False, True, False, False, False]


def test_a_failed_operand_call_is_the_answer(fake):
    async def fetched(request, conn):
        return {'fn': FN, 'address': 1, 'name': 'IsFaster', 'owner': 'Mine_C', 'code': compare_code()}

    async def stale(request, conn):
        return Error('stale_ref', 'ue: ref 12 (0x7ff600001000) is stale')
    fake.on(SCRIPT_CHUNK, fetched)
    fake.on(SYMBOLS_CHUNK, stale)
    answer = run(fake, lambda tools: bytecode(tools, FN))
    assert not answer.ok and error_of(answer.text)['kind'] == 'stale_ref'


def test_unresolved_operands_keep_their_addresses(fake):
    async def fetched(request, conn):
        b = Bytes()
        b.op(ex.FinalFunction).ptr(Print).local(0x30000000).op(ex.EndFunctionParms)
        return {'fn': FN, 'address': 1, 'name': 'F', 'code': bytes(b.b)}

    async def nothing(request, conn):
        return {'objects': [False], 'properties': [False], 'names': {}}
    fake.on(SCRIPT_CHUNK, fetched)
    fake.on(SYMBOLS_CHUNK, nothing)
    out = value(run(fake, lambda tools: bytecode(tools, FN)))
    assert out['function'] == 'F' and 'functions' not in out
    assert [row['text'] for row in out['statements']] == ['fn@0x20000600(prop@0x30000000)']


def test_bytecode_refuses_a_negative_entry_or_to_before_any_call(fake):
    async def body(tools):
        return await bytecode(tools, FN, entry=-1), await bytecode(tools, FN, to=-4)
    entry, to = run(fake, body)
    assert not entry.ok and 'entry must be at least 0' in entry.text
    assert not to.ok and 'to must be at least 0' in to.text
    assert fake.requests == []


def test_uber_graph_still_decodes_when_events_unavailable(fake):
    graph = Bytes()
    graph.op(ex.LetBool).local(Result).op(ex.True_)
    graph.op(ex.Return).op(ex.Nothing).op(ex.EndOfScript)

    async def fetched(request, conn):
        return {'fn': GRAPH, 'address': Graph, 'name': 'ExecuteUbergraph_Mine', 'owner': 'Mine_C',
                'code': bytes(graph.b), 'events_note': 'uber graph events unavailable: ue.funcs: layout check failed'}
    fake.on(SCRIPT_CHUNK, fetched)
    fake.on(SYMBOLS_CHUNK, symbols)
    out = value(run(fake, lambda tools: bytecode(tools, GRAPH)))
    assert [row['text'] for row in out['statements']] == ['Faster = true', 'return', 'end']
    assert 'events' not in out
    assert 'uber graph events unavailable' in out['note']


def test_the_vector_structs_size_picks_float_or_double_constants(fake):
    sizes = iter([12, 24, None])

    async def fetched(request, conn):
        b = Bytes()
        b.op(ex.VectorConst).f32(1.0).f32(2.0).f32(3.0).op(ex.EndOfScript)
        found = {'fn': FN, 'address': 1, 'name': 'F', 'code': bytes(b.b)}
        size = next(sizes)
        if size is not None:
            found['vector_size'] = size
        return found
    fake.on(SCRIPT_CHUNK, fetched)
    fake.on(SYMBOLS_CHUNK, symbols)

    async def body(tools):
        return await bytecode(tools, FN), await bytecode(tools, FN), await bytecode(tools, FN)
    floats, doubles, unknown = run(fake, body)
    assert [row['text'] for row in value(floats)['statements']] == ['Vector(1.0, 2.0, 3.0)', 'end']
    assert 'stopped' in value(doubles)
    assert value(unknown)['stopped'].endswith('the engine generation is unknown')


def test_a_cut_bytecode_points_at_its_own_arguments_never_at_last(fake):
    async def fetched(request, conn):
        return {'fn': FN, 'address': 0x7ff600001000, 'name': 'IsFaster', 'owner': 'Mine_C', 'code': compare_code()}
    fake.on(SCRIPT_CHUNK, fetched)
    fake.on(SYMBOLS_CHUNK, symbols)
    answer = run(fake, lambda tools: bytecode(tools, 'Mine_C', 'IsFaster', max_chars=200))
    more = ' '.join(json.loads(answer.text)['digest']['more'])
    assert answer.ok and 'match' in more and 'entry' in more and 'max_chars' in more
    assert more.startswith('This tool keeps no session') and 'last' not in more and 'return' not in more
    assert [request.session for request in fake.requests] == [None, None]               # the decode is built here
    assert 'session' not in bytecode_schema()['properties']


def test_alternatives_and_the_jumps_entering_a_statement(fake):
    loop = Bytes()
    loop.op(ex.PushExecutionFlow).u32(0x1f)                         # +0x0: push the return
    loop.op(ex.LetBool).local(Result).op(ex.True_)                  # +0x5
    loop.op(ex.JumpIfNot).u32(0x5).local(Result)                    # +0x10: back to +0x5
    loop.op(ex.PopExecutionFlow)                                    # +0x1e
    loop.op(ex.Return).op(ex.Nothing).op(ex.EndOfScript)            # +0x1f
    code = bytes(loop.b)

    async def fetched(request, conn):
        return {'fn': FN, 'address': 1, 'name': 'Loop', 'owner': 'Mine_C', 'code': code}
    fake.on(SCRIPT_CHUNK, fetched)
    fake.on(SYMBOLS_CHUNK, symbols)
    out = value(run(fake, lambda tools: bytecode(tools, FN)))
    rows = {row['offset']: row for row in out['statements']}
    assert rows['+0x5']['from'] == ['+0x10']
    assert rows['+0x1f']['from'] == ['+0x0']
    assert 'from' not in rows['+0x0']
    both = value(run(fake, lambda tools: bytecode(tools, FN, match='pop|RETURN')))
    assert [row['op'] for row in both['statements']] == ['PopExecutionFlow', 'Return']
    assert both['statements'][1]['from'] == ['+0x0']


def test_the_bytecode_tool_takes_offsets_as_it_prints_them(fake):
    seen = {}

    async def fetched(request, conn):
        return {'fn': FN, 'address': 1, 'name': 'IsFaster', 'owner': 'Mine_C', 'code': compare_code()}
    fake.on(SCRIPT_CHUNK, fetched)
    fake.on(SYMBOLS_CHUNK, symbols)
    code = compare_code()
    third = code.index(bytes([ex.LetBool]))
    answer = run(fake, lambda tools: _bytecode(tools, {'object': FN, 'entry': f'+0x{third:x}', 'to': f'0x{len(code):x}'}))
    assert [row['offset'] for row in value(answer)['statements']][0] == f'+0x{third:x}'
    schema = bytecode_schema()['properties']
    assert {'type': 'string'} in schema['entry']['anyOf'] and {'type': 'string'} in schema['to']['anyOf']
