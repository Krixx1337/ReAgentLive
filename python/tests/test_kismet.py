"""The Kismet decoder (reagentlive.ue.kismet) on synthetic bytecode shaped like a compiled
Blueprint's: the native decoder's test vectors, so both decoders agree statement for
statement, plus edge cases. Pointers and names are made up, except in the captured UE4 event."""
import struct

from reagentlive.ue.kismet import (INLINE_EVENT, NAMES, Object, Operands, Property, Symbols, cast, collect, decode,
                                entries, ex, op_name, real, render)


class Bytes:
    """Little-endian bytecode, written opcode by opcode."""
    def __init__(self):
        self.b = bytearray()

    def op(self, v):
        self.b.append(v)
        return self

    def put(self, fmt, v):
        self.b += struct.pack('<' + fmt, v)
        return self

    def u32(self, v): return self.put('I', v)
    def i32(self, v): return self.put('i', v)
    def u16(self, v): return self.put('H', v)
    def f32(self, v): return self.put('f', v)
    def f64(self, v): return self.put('d', v)
    def ptr(self, p): return self.put('Q', p)

    def name(self, index, number=0):
        return self.i32(index).i32(index).i32(number)

    def local(self, p):
        return self.op(ex.LocalVariable).ptr(p)

    def __len__(self):
        return len(self.b)


Speed, Wide, Limit, Result, Out = 0x10000100, 0x10000200, 0x10000300, 0x10000400, 0x10000500
Vehicle, Params, Magnitude, Items = 0x10000600, 0x10000700, 0x10000800, 0x10000900
Greater, Multiply, Suppress, Graph, Tag, Print = 0x20000100, 0x20000200, 0x20000300, 0x20000400, 0x20000500, 0x20000600
GetSpeed, Alive = 501, 502


def names():
    return Symbols(
        properties={Speed: Property('Speed', 'FloatProperty'), Wide: Property('SpeedDouble', 'DoubleProperty'),
                    Limit: Property('Limit', 'DoubleProperty'), Result: Property('Faster', 'BoolProperty'),
                    Out: Property('ReturnValue', 'BoolProperty'), Vehicle: Property('Vehicle', 'ObjectProperty'),
                    Params: Property('Parameters', 'StructProperty'), Magnitude: Property('Magnitude', 'FloatProperty'),
                    Items: Property('Items', 'ArrayProperty')},
        objects={Greater: Object('Greater_DoubleDouble', 'KismetMathLibrary'),
                 Multiply: Object('Multiply_DoubleDouble', 'KismetMathLibrary'),
                 Suppress: Object('Suppress', 'SuppressionComponent'), Graph: Object('ExecuteUbergraph_Mine', 'Mine_C'),
                 Tag: Object('GameplayTag', ''), Print: Object('PrintString', 'KismetSystemLibrary')},
        names={GetSpeed: 'GetSpeedKPH', Alive: 'State.Alive'})


def texts(decoded):
    symbols = names()
    return [render(s, symbols) for s in decoded.statements]


def test_a_comparison_through_a_context_call_a_cast_and_a_math_operator():
    b = Bytes()
    # Speed = Vehicle.GetSpeedKPH()
    (b.op(ex.Let).ptr(Speed).local(Speed)
     .op(ex.Context).local(Vehicle).u32(14).ptr(Speed)
     .op(ex.VirtualFunction).name(GetSpeed).op(ex.EndFunctionParms))
    at_cast = len(b)
    # SpeedDouble = double(Speed); the destination property may be null.
    b.op(ex.Let).ptr(0).local(Wide).op(ex.Cast).op(cast.FloatToDouble).local(Speed)
    # Faster = SpeedDouble > Limit
    b.op(ex.LetBool).local(Result).op(ex.CallMath).ptr(Greater).local(Wide).local(Limit).op(ex.EndFunctionParms)
    b.op(ex.LetBool).op(ex.LocalOutVariable).ptr(Out).local(Result)
    b.op(ex.Return).op(ex.LocalOutVariable).ptr(Out)
    b.op(ex.EndOfScript)
    decoded = decode(b.b)
    assert decoded.stopped == ''
    assert len(decoded.statements) == 6
    assert decoded.statements[1].offset == at_cast
    assert op_name(decoded.statements[2].op) == 'LetBool'
    assert texts(decoded) == ['Speed = Vehicle.GetSpeedKPH()', 'SpeedDouble = double(Speed)',
                              'Faster = SpeedDouble > Limit', 'ReturnValue = Faster', 'return ReturnValue', 'end']
    operands = Operands()
    for s in decoded.statements:
        collect(s, operands)
    assert operands.properties == {Speed, Wide, Limit, Result, Out, Vehicle}
    assert operands.objects == {Greater}
    assert operands.names == {GetSpeed}


def test_constants_struct_members_nested_operators_and_flow():
    b = Bytes()
    b.op(ex.PushExecutionFlow).u32(0x99)
    (b.op(ex.JumpIfNot).u32(0x40).op(ex.CallMath).ptr(Greater)
     .op(ex.StructMemberContext).ptr(Magnitude).local(Params).op(ex.DoubleConst).f64(0.5).op(ex.EndFunctionParms))
    (b.op(ex.Let).ptr(Wide).local(Wide).op(ex.CallMath).ptr(Multiply)
     .op(ex.CallMath).ptr(Multiply).local(Limit).op(ex.FloatConst).f32(2.0).op(ex.EndFunctionParms)
     .op(ex.IntConst).i32(-3).op(ex.EndFunctionParms))
    (b.op(ex.Context).local(Vehicle).u32(0).ptr(0)
     .op(ex.FinalFunction).ptr(Suppress).op(ex.ByteConst).op(5)
     .op(ex.StructConst).ptr(Tag).i32(12).op(ex.NameConst).name(Alive)
     .op(ex.BitFieldConst).ptr(Result).op(1).op(ex.EndStructConst)
     .op(ex.EndFunctionParms))
    (b.op(ex.FinalFunction).ptr(Print).op(ex.StringConst).op(ord('h')).op(ord('i')).op(0)
     .op(ex.ArrayGetByRef).local(Items).op(ex.IntOne).op(ex.True_).op(ex.NoObject).op(ex.EndFunctionParms))
    b.op(ex.PopExecutionFlowIfNot).local(Result)
    b.op(ex.Jump).u32(0x10)
    b.op(ex.PopExecutionFlow)
    b.op(ex.EndOfScript)
    decoded = decode(b.b)
    assert decoded.stopped == ''
    assert texts(decoded) == ['push +0x99', 'if !(Parameters.Magnitude > 0.5) goto +0x40',
                              'SpeedDouble = (Limit * 2.0) * -3', "Vehicle.Suppress(5, GameplayTag{'State.Alive', true})",
                              'KismetSystemLibrary.PrintString("hi", Items[1], true, None)', 'if !Faster pop',
                              'goto +0x10', 'pop', 'end']


def test_switch_values_arrays_and_names_with_a_number():
    b = Bytes()
    (b.op(ex.Let).ptr(Wide).local(Wide).op(ex.SwitchValue).u16(2).u32(0x50).local(Speed)
     .op(ex.IntZero).u32(0x30).op(ex.DoubleConst).f64(1.0)
     .op(ex.IntOne).u32(0x40).op(ex.DoubleConst).f64(2.5)
     .op(ex.DoubleConst).f64(0.0))
    b.op(ex.SetArray).local(Items).op(ex.NameConst).name(Alive, 3).op(ex.NameConst).name(7777).op(ex.EndArray)
    b.op(ex.EndOfScript)
    decoded = decode(b.b)
    assert decoded.stopped == ''
    assert texts(decoded) == ['SpeedDouble = switch(Speed) {0: 1.0; 1: 2.5; default: 0.0}',
                              "Items = ['State.Alive_2', '#7777']", 'end']


def test_an_unknown_opcode_or_a_cut_operand_stops_the_decode():
    b = Bytes()
    b.local(Speed).op(0x08).op(ex.EndOfScript)
    decoded = decode(b.b)
    assert len(decoded.statements) == 1
    assert decoded.stopped == 'unknown 0x08 at +0x9'

    cut = Bytes()
    cut.op(ex.Let).ptr(Speed).local(Speed).op(ex.IntConst).op(1)
    decoded = decode(cut.b)
    assert decoded.statements == [] and decoded.stopped.startswith('truncated at')

    params = Bytes()   # a call whose parameter list never ends
    params.op(ex.FinalFunction).ptr(Print).op(ex.IntOne)
    assert decode(params.b).stopped.startswith('truncated at')

    unknown_cast = Bytes()
    unknown_cast.op(ex.Cast).op(0x09).local(Speed)
    assert decode(unknown_cast.b).stopped == 'unknown cast 0x09 at +0x0'
    assert decode(b.b, 100).stopped.startswith('offset +0x64 is past the end')


def test_an_uber_graphs_entries_and_one_event_read_alone():
    stub = Bytes()   # an event stub: call the graph with its entry offset, then return
    (stub.op(ex.LocalFinalFunction).ptr(Graph).op(ex.IntConst).i32(0x0b).op(ex.EndFunctionParms)
     .op(ex.Return).op(ex.Nothing).op(ex.EndOfScript))
    found = []
    for s in decode(stub.b).statements:
        entries(s, Graph, found)
    assert found == [0x0b]
    found = []
    for s in decode(stub.b).statements:
        entries(s, Print, found)
    assert found == []

    graph = Bytes()   # two events: the dispatch at +0x0 and one after it
    graph.op(ex.ComputedJump).local(Speed)
    graph.op(ex.Let).ptr(Speed).local(Speed).op(ex.IntOne)   # never reached by an event read
    second = len(graph)
    graph.op(ex.LetBool).local(Result).op(ex.True_)
    graph.op(ex.PopExecutionFlow)
    graph.op(ex.Return).op(ex.Nothing)
    graph.op(ex.EndOfScript)
    one = decode(graph.b, second, True)
    assert one.stopped == ''
    assert texts(one) == ['Faster = true', 'pop']
    assert len(decode(graph.b, 0, True).statements) == 1
    assert texts(decode(graph.b))[-1] == 'end'


def test_unresolved_operands_keep_their_addresses():
    b = Bytes()
    b.op(ex.Let).ptr(0x30000000).op(ex.InstanceVariable).ptr(0x30000000).op(ex.ObjectConst).ptr(0x40000000)
    b.op(ex.CallMath).ptr(0x50000000).op(ex.VirtualFunction).name(9).op(ex.EndFunctionParms).op(ex.EndFunctionParms)
    assert texts(decode(b.b)) == ['prop@0x30000000 = obj@0x40000000', 'fn@0x50000000(#9())']


def test_an_object_to_interface_cast_reads_no_class_pointer():
    b = Bytes()
    b.op(ex.Let).ptr(0).local(Vehicle).op(ex.Cast).op(cast.ObjectToInterface).local(Vehicle)
    b.op(ex.EndOfScript)
    decoded = decode(b.b)
    assert decoded.stopped == ''
    assert texts(decoded) == ['Vehicle = interface(Vehicle)', 'end']
    operands = Operands()
    for s in decoded.statements:
        collect(s, operands)
    assert operands.objects == set()


def test_newer_opcodes_field_paths_instrumentation_transactions_and_markers():
    b = Bytes()
    b.op(ex.EndParmValue).op(ex.DeprecatedOp4A)
    b.op(ex.FieldPathConst).op(ex.PropertyConst).ptr(Speed)
    b.op(ex.InstrumentationEvent).op(7)
    b.op(ex.InstrumentationEvent).op(INLINE_EVENT).name(Alive)
    (b.op(ex.AutoRtfmTransact).i32(3).u32(0x80)
     .op(ex.Let).ptr(Speed).local(Speed).op(ex.IntOne)
     .op(ex.AutoRtfmAbortIfNot).local(Result)
     .op(ex.AutoRtfmStopTransact).i32(3).op(1))
    b.op(ex.AutoRtfmAbort)
    b.op(ex.EndOfScript)
    decoded = decode(b.b)
    assert decoded.stopped == ''
    assert texts(decoded) == ['end parm value', 'nop 4a', 'field property Speed', 'instrument 7',
                              "instrument inline 'State.Alive'", 'transact 3 {Speed = 1, if !Faster abort transact}',
                              'abort transact', 'end']
    assert len(decoded.statements) == 8
    assert decoded.statements[5].children[-1].op == ex.AutoRtfmStopTransact
    assert op_name(ex.AutoRtfmTransact) == 'AutoRtfmTransact'

    open_ = Bytes()   # a transaction without its stop is cut
    open_.op(ex.AutoRtfmTransact).i32(1).u32(0).op(ex.IntOne)
    assert decode(open_.b).stopped.startswith('truncated at')


def test_string_constants_decode_to_text():
    b = Bytes()   # Latin-1 "café"; UTF-16 "é€😀" and an unpaired high surrogate
    b.op(ex.StringConst).op(ord('c')).op(ord('a')).op(ord('f')).op(0xE9).op(0)
    b.op(ex.UnicodeStringConst)
    for unit in (0xE9, 0x20AC, 0xD83D, 0xDE00, 0xD800, ord('x'), 0):
        b.u16(unit)
    decoded = decode(b.b)
    assert decoded.stopped == ''
    assert [s.text for s in decoded.statements] == ['café', 'é€\U0001F600�x']


# Edge cases beyond the native decoder's vectors

def test_empty_bytes_and_a_cut_name_or_pointer():
    assert decode(b'').stopped == 'offset +0x0 is past the end (+0x0)'
    assert decode(bytes([ex.NameConst, 1, 0, 0])).stopped == 'truncated at +0x1'
    assert decode(bytes([ex.LocalVariable, 0, 0])).stopped == 'truncated at +0x1'
    cut = decode(bytes([ex.EndParmValue, ex.ObjectConst, 1]))
    assert len(cut.statements) == 1 and cut.stopped == 'truncated at +0x2'


def test_an_unknown_opcode_nested_in_a_call_names_its_own_offset():
    b = Bytes()
    b.op(ex.Nothing).op(ex.FinalFunction).ptr(Print).op(ex.IntOne).op(0xEE).op(ex.EndFunctionParms)
    decoded = decode(b.b)
    assert [op_name(s.op) for s in decoded.statements] == ['Nothing']
    assert decoded.stopped == 'unknown 0xee at +0xb'
    assert op_name(0xEE) == '' and op_name(ex.EndFunctionParms) == ''


def test_an_unknown_text_literal_stops_and_deep_nesting_is_refused():
    assert decode(bytes([ex.TextConst, 9])).stopped == 'unknown text literal 0x09 at +0x0'
    deep = bytes([ex.Return] * 300 + [ex.Nothing])
    assert decode(deep).stopped.startswith('nested too deep at')


def test_reals_print_as_the_shortest_round_trip_text():
    assert [real(v, False) for v in (2.0, 0.5, 1e5, 123456.0, 1e16, -3.0, 1e-7, 0.0)] == \
        ['2.0', '0.5', '1e+05', '123456.0', '1e+16', '-3.0', '1e-07', '0.0']
    assert real(struct.unpack('<f', struct.pack('<f', 0.1))[0], True) == '0.1'
    assert real(float('inf'), False) == 'inf' and real(float('nan'), True) == 'nan'


def test_vectors_text_and_containers_render():
    b = Bytes()
    b.op(ex.VectorConst).f64(1.0).f64(-2.5).f64(0.0)
    b.op(ex.Vector3fConst).f32(0.25).f32(1.0).f32(3.0)
    b.op(ex.TextConst).op(3).op(ex.StringConst).op(ord('a')).op(0)
    b.op(ex.SetMap).local(Items).i32(1).op(ex.IntOne).op(ex.True_).op(ex.EndMap)
    b.op(ex.ArrayConst).ptr(Speed).i32(2).op(ex.IntZero).op(ex.IntOne).op(ex.EndArrayConst)
    b.op(ex.MetaCast).ptr(Tag).local(Vehicle)
    decoded = decode(b.b)
    assert decoded.stopped == ''
    assert texts(decoded) == ['Vector(1.0, -2.5, 0.0)', 'Vector(0.25, 1.0, 3.0)', 'Text("a")', 'Items = {1: true}',
                              '[0, 1]', 'CastClass<GameplayTag>(Vehicle)']


# Engine generations: UE4 cast tokens, float vectors, the opcode table

def test_ue4_primitive_casts_decode_beside_ue5_casts():
    b = Bytes()
    b.op(ex.LetBool).local(Result).op(ex.Cast).op(cast.ObjectToBool4).local(Vehicle)
    b.op(ex.LetBool).local(Result).op(ex.Cast).op(cast.InterfaceToBool4).local(Vehicle)
    b.op(ex.Let).ptr(0).local(Vehicle).op(ex.Cast).op(cast.ObjectToInterface4).local(Vehicle)
    b.op(ex.LetBool).local(Result).op(ex.Cast).op(cast.ObjectToBool).local(Vehicle)
    b.op(ex.LetBool).local(Result).op(ex.Cast).op(cast.InterfaceToBool).local(Vehicle)
    b.op(ex.Let).ptr(0).local(Limit).op(ex.Cast).op(cast.DoubleToFloat).local(Wide)
    b.op(ex.EndOfScript)
    decoded = decode(b.b)
    assert decoded.stopped == ''
    assert texts(decoded) == ['Faster = bool(Vehicle)', 'Faster = bool(Vehicle)', 'Vehicle = interface(Vehicle)',
                              'Faster = bool(Vehicle)', 'Faster = bool(Vehicle)', 'Limit = float(SpeedDouble)', 'end']
    for unknown in (0x05, 0x45, 0x48):
        odd = Bytes()
        odd.op(ex.Cast).op(unknown).local(Speed)
        assert decode(odd.b).stopped == f'unknown cast 0x{unknown:02x} at +0x0'


# An event's opening statements as a UE4 build compiled them (pointers as captured): the comparison at
# +0xea takes a float vector constant, then a float tolerance. Read as doubles, the vector ran 12 bytes
# into the next statement and the decode stopped at a pointer's byte.
UE4_EVENT = bytes.fromhex(
    '5f0000331e79bb0100006820b2d56dbb010000172080e78477bb01000016140080321e79bb0100006840022a5cbb0100000000331e79'
    'bb010000164f0080321e79bb0100005f0080381e79bb0100001ca053235cbb01000016190000331e79bb010000320000000000000000'
    '000000455dfb25005dfb2500000000000080381e79bb01000000803a1e79bb0100000000321e79bb0100000080521e79bb0100001614'
    '0000521e79bb0100006840022a5cbb0100000000321e79bb010000164f0000521e79bb010000071509000000003a1e79bb0100005f00'
    '80381e79bb0100001ca053235cbb01000016140000381e79bb01000068e043de6dbb0100000080391e79bb0100002300000000000000'
    '00000000001e17b7d138160f80371e79bb0100000080371e79bb010000190080381e79bb0100000a00000080371e79bb0100001ce019'
    '806dbb010000161400003e1e79bb0100000000381e79bb010000')


def test_ue4_vector_constants_hold_floats():
    narrow = decode(UE4_EVENT, wide=False)
    assert narrow.stopped == ''
    assert [s.offset for s in narrow.statements][-4:] == [0xd6, 0xea, 0x119, 0x14b]
    comparison = narrow.statements[-3]
    assert render(comparison, Symbols()).endswith('(prop@0x1bb791e3980, Vector(0.0, 0.0, 0.0), 1e-04)')
    assert decode(UE4_EVENT, wide=True).stopped == 'unknown 0xbb at +0x131'
    assert decode(UE4_EVENT, wide=None).stopped == \
        '0x23 at +0x106: vector constants unreadable, the engine generation is unknown'

    b = Bytes()
    b.op(ex.RotationConst).f32(0.5).f32(90.0).f32(-1.0)
    b.op(ex.TransformConst)
    for v in (0.0, 0.0, 0.0, 1.0, 1.0, 2.0, 3.0, 1.0, 1.0, 1.0):
        b.f32(v)
    b.op(ex.VectorConst).f32(0.1).f32(0.0).f32(0.0)
    decoded = decode(b.b, wide=False)
    assert decoded.stopped == ''
    assert texts(decoded) == ['Rotator(0.5, 90.0, -1.0)',
                              'Transform(0.0, 0.0, 0.0, 1.0, 1.0, 2.0, 3.0, 1.0, 1.0, 1.0)', 'Vector(0.1, 0.0, 0.0)']


# Script.h's opcodes no engine generation defines (UE4 and UE5; 0x47 and 0x49 are kept free for UE4's
# cast tokens), and the list terminators read by their list: every other byte up to the last opcode decodes.
UNUSED = {0x03, 0x05, 0x08, 0x0A, 0x0D, 0x0E, 0x10, 0x47, 0x49, 0x56, 0x57, 0x58, 0x59, 0x6E, 0x6F}
TERMINATORS = {ex.EndFunctionParms, ex.EndStructConst, ex.EndArray, ex.EndSet, ex.EndMap, ex.EndSetConst,
               ex.EndMapConst, ex.EndArrayConst}


def test_every_opcode_of_either_generation_is_known():
    assert set(range(ex.AutoRtfmAbort + 1)) - UNUSED - TERMINATORS == set(NAMES)
    for op in UNUSED:
        assert decode(bytes([op])).stopped == f'unknown 0x{op:02x} at +0x0'


def test_an_event_follows_its_branches_and_pushes_past_a_pop():
    b = Bytes()
    b.op(ex.ComputedJump).local(Speed)                      # the dispatch, never part of the event
    entry = len(b)
    b.op(ex.PushExecutionFlow).u32(0)                       # patched: the sequence's second pin
    b.op(ex.JumpIfNot).u32(0).local(Result)                 # patched: past the pop
    b.op(ex.LetBool).local(Result).op(ex.True_)
    b.op(ex.PopExecutionFlow)
    branch = len(b)
    b.op(ex.LetBool).local(Result).op(ex.False_)
    b.op(ex.PopExecutionFlow)
    b.op(ex.Let).ptr(Speed).local(Speed).op(ex.IntOne)     # another event's, never reached
    b.op(ex.Return).op(ex.Nothing)
    pin = len(b)
    b.op(ex.Let).ptr(Speed).local(Speed).op(ex.IntZero)
    b.op(ex.Return).op(ex.Nothing)
    b.op(ex.EndOfScript)
    b.b[entry + 1:entry + 5] = struct.pack('<I', pin)
    b.b[entry + 6:entry + 10] = struct.pack('<I', branch)
    one = decode(b.b, entry, True)
    assert one.stopped == ''
    assert texts(one) == [f'push +0x{pin:x}', f'if !Faster goto +0x{branch:x}', 'Faster = true', 'pop',
                          'Faster = false', 'pop', 'Speed = 0', 'return']
