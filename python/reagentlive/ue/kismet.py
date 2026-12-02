"""Kismet bytecode (UStruct::Script) as statements, ported from the C++ decoder in the native library
so both agree statement for statement. `decode` reads the bytes into expression
trees, `collect` lists the pointers and names they hold, `render` prints them with
resolved symbols.

    decoded = decode(code)
    operands = Operands()
    for statement in decoded.statements:
        collect(statement, operands)
    texts = [render(statement, symbols) for statement in decoded.statements]

Opcodes and operand sizes are UE4's and UE5's public Script.h and
ScriptSerialization.h: a property or object operand is an 8-byte pointer, a script
name 12 bytes (comparison index, display index, number), a skip or jump offset 4
bytes. The two generations share every opcode (UE5 only adds some); they differ in
the cast tokens (both sets decode, as their values do not overlap) and in vector,
rotator and transform constants: doubles in UE5, floats in UE4 (`wide`: the
caller reads it from the engine's Vector struct, 24 or 12 bytes). An opcode not
listed stops the decode (`stopped`); nothing is guessed. Pure.
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field


class ex:
    """EExprToken values this decoder reads."""
    LocalVariable, InstanceVariable, DefaultVariable, Return, Jump = 0x00, 0x01, 0x02, 0x04, 0x06
    JumpIfNot, Assert, Nothing, NothingInt32, Let = 0x07, 0x09, 0x0B, 0x0C, 0x0F
    BitFieldConst, ClassContext = 0x11, 0x12
    MetaCast, LetBool, EndParmValue, EndFunctionParms, Self, Skip, Context = 0x13, 0x14, 0x15, 0x16, 0x17, 0x18, 0x19
    ContextFailSilent, VirtualFunction, FinalFunction, IntConst, FloatConst = 0x1A, 0x1B, 0x1C, 0x1D, 0x1E
    StringConst, ObjectConst, NameConst, RotationConst, VectorConst = 0x1F, 0x20, 0x21, 0x22, 0x23
    ByteConst, IntZero, IntOne, True_, False_, TextConst, NoObject = 0x24, 0x25, 0x26, 0x27, 0x28, 0x29, 0x2A
    TransformConst, IntConstByte, NoInterface, DynamicCast, StructConst = 0x2B, 0x2C, 0x2D, 0x2E, 0x2F
    EndStructConst, SetArray, EndArray, PropertyConst, UnicodeStringConst = 0x30, 0x31, 0x32, 0x33, 0x34
    Int64Const, UInt64Const, DoubleConst, Cast, SetSet, EndSet = 0x35, 0x36, 0x37, 0x38, 0x39, 0x3A
    SetMap, EndMap, SetConst, EndSetConst, MapConst, EndMapConst = 0x3B, 0x3C, 0x3D, 0x3E, 0x3F, 0x40
    Vector3fConst, StructMemberContext, LetMulticastDelegate, LetDelegate = 0x41, 0x42, 0x43, 0x44
    LocalVirtualFunction, LocalFinalFunction, LocalOutVariable, DeprecatedOp4A = 0x45, 0x46, 0x48, 0x4A
    InstanceDelegate, PushExecutionFlow, PopExecutionFlow, ComputedJump = 0x4B, 0x4C, 0x4D, 0x4E
    PopExecutionFlowIfNot, Breakpoint, InterfaceContext, ObjToInterfaceCast, EndOfScript = 0x4F, 0x50, 0x51, 0x52, 0x53
    CrossInterfaceCast, InterfaceToObjCast, WireTracepoint, SkipOffsetConst = 0x54, 0x55, 0x5A, 0x5B
    AddMulticastDelegate, ClearMulticastDelegate, Tracepoint, LetObj = 0x5C, 0x5D, 0x5E, 0x5F
    LetWeakObjPtr, BindDelegate, RemoveMulticastDelegate, CallMulticastDelegate = 0x60, 0x61, 0x62, 0x63
    LetValueOnPersistentFrame, ArrayConst, EndArrayConst, SoftObjectConst = 0x64, 0x65, 0x66, 0x67
    CallMath, SwitchValue, InstrumentationEvent, ArrayGetByRef = 0x68, 0x69, 0x6A, 0x6B
    ClassSparseDataVariable, FieldPathConst = 0x6C, 0x6D
    AutoRtfmTransact, AutoRtfmStopTransact, AutoRtfmAbortIfNot, AutoRtfmAbort = 0x70, 0x71, 0x72, 0x73


# EScriptInstrumentation::Type (EX_InstrumentationEvent's operand); an inline event carries a script name after it.
INLINE_EVENT = 4


class cast:
    """ECastToken (EX_Cast's first operand): UE5's, then UE4's (EX_PrimitiveCast)."""
    ObjectToInterface, ObjectToBool, InterfaceToBool, DoubleToFloat, FloatToDouble = 0x00, 0x01, 0x02, 0x03, 0x04
    ObjectToInterface4, ObjectToBool4, InterfaceToBool4 = 0x46, 0x47, 0x49


CASTS = frozenset(vars(cast)[name] for name in vars(cast) if not name.startswith('_'))


class text:
    """EBlueprintTextLiteralType (EX_TextConst's first operand)."""
    Empty, Localized, Invariant, LiteralString, StringTableEntry = 0, 1, 2, 3, 4


# The opcode's Script.h name without its EX_ prefix.
NAMES = {value: name for name, value in vars(ex).items() if not name.startswith('_')}
NAMES.update({ex.True_: 'True', ex.False_: 'False', ex.ContextFailSilent: 'Context_FailSilent'})
for _marker in (ex.EndFunctionParms, ex.EndStructConst, ex.EndArray, ex.EndSet, ex.EndMap, ex.EndSetConst,
                ex.EndMapConst, ex.EndArrayConst):
    del NAMES[_marker]   # terminators, read by their list, never decoded alone


@dataclass(slots=True)
class ScriptName:
    index: int = 0
    display: int = 0
    number: int = 0


@dataclass(slots=True)
class Expr:
    """One expression. Which members hold what depends on `op` (Reader.expression's cases)."""
    offset: int = 0                 # of the opcode byte
    op: int = 0
    sub: int = 0                    # cast token, text literal type, assert's debug flag, instrumentation type;
                                    # a vector, rotator or transform constant: 1 when its components are floats
    pointer: int = 0                # property, function, class or object; Context: the r-value property
    pointer2: int = 0               # MapConst: the value property
    name: ScriptName = field(default_factory=ScriptName)
    integer: int = 0                # integer constants, counts, struct size, assert line
    uinteger: int = 0               # UInt64Const
    target: int = 0                 # jump, push, skip and switch offsets
    values: list[float] = field(default_factory=list)   # float and double constants, vectors, rotators, transforms
    text: str = ''                  # string constants
    children: list[Expr] = field(default_factory=list)


@dataclass
class Decoded:
    statements: list[Expr] = field(default_factory=list)
    stopped: str = ''               # why the decode stopped early ("unknown 0xNN at +0xOFF"); empty at the end


_FORMATS = {1: '<B', 2: '<H', 4: '<I', 8: '<Q'}


class Reader:
    def __init__(self, data: bytes, at: int, wide: bool | None = True):
        self.data, self.at, self.error, self.wide = data, at, '', wide

    @property
    def failed(self) -> bool:
        return bool(self.error)

    def done(self) -> bool:
        return self.at >= len(self.data)

    def peek(self) -> int:
        return self.data[self.at] if self.at < len(self.data) else 0

    def fail(self, why: str):
        if not self.error:
            self.error = why

    def read(self, fmt: str):
        if self.failed:
            return 0
        size = struct.calcsize(fmt)
        if self.at > len(self.data) or len(self.data) - self.at < size:
            self.fail(f'truncated at +0x{self.at:x}')
            return 0
        value = struct.unpack_from(fmt, self.data, self.at)[0]
        self.at += size
        return value

    def u8(self): return self.read('<B')
    def u16(self): return self.read('<H')
    def u32(self): return self.read('<I')
    def i32(self): return self.read('<i')
    def i64(self): return self.read('<q')
    def u64(self): return self.read('<Q')
    def f32(self): return float(self.read('<f'))
    def f64(self): return float(self.read('<d'))

    def reals(self, e: Expr, n: int) -> list[float]:
        """A vector's, rotator's or transform's n components: doubles (UE5) or floats (UE4)."""
        if self.wide is None:
            self.fail(f'0x{e.op:02x} at +0x{e.offset:x}: vector constants unreadable, the engine generation is unknown')
            return []
        e.sub = 0 if self.wide else 1
        return [self.f64() if self.wide else self.f32() for _ in range(n)]

    def script_name(self) -> ScriptName:
        index = self.i32()
        display = self.i32()
        return ScriptName(index, display, self.i32())

    def ansi(self) -> str:
        """EX_StringConst: Latin-1 bytes, one code point each."""
        out = []
        while not self.failed:
            c = self.u8()
            if not c:
                break
            out.append(chr(c))
        return ''.join(out)

    def utf16(self) -> str:
        """EX_UnicodeStringConst: UTF-16; a surrogate pair is one code point, an unpaired surrogate U+FFFD."""
        out = []
        while not self.failed:
            c = self.u16()
            if not c:
                break
            if 0xD800 <= c <= 0xDBFF and self.at <= len(self.data) and len(self.data) - self.at >= 2:
                low = struct.unpack_from('<H', self.data, self.at)[0]
                if 0xDC00 <= low <= 0xDFFF:
                    self.at += 2
                    c = 0x10000 + ((c - 0xD800) << 10) + (low - 0xDC00)
            if 0xD800 <= c <= 0xDFFF:
                c = 0xFFFD
            out.append(chr(c))
        return ''.join(out)

    def expression(self, e: Expr, depth: int = 0) -> bool:
        """One expression; False (with `error`) when it cannot be read."""
        if self.failed:
            return False
        if depth > 256:
            self.fail(f'nested too deep at +0x{self.at:x}')
            return False
        e.offset = self.at
        e.op = self.u8()
        if self.failed:
            return False

        def child() -> bool:
            e.children.append(Expr())
            return self.expression(e.children[-1], depth + 1)

        def until(end: int) -> bool:
            while not self.failed:
                if self.done():
                    self.fail(f'truncated at +0x{self.at:x}')
                    return False
                if self.peek() == end:
                    self.at += 1
                    return True
                if not child():
                    return False
            return False

        op = e.op
        if op in _POINTER_ONLY:
            e.pointer = self.u64()
        elif op in _ONE_CHILD:
            child()
        elif op in (ex.Jump, ex.PushExecutionFlow, ex.SkipOffsetConst):
            e.target = self.u32()
        elif op in (ex.JumpIfNot, ex.Skip):
            e.target = self.u32()
            child()
        elif op == ex.Assert:
            e.integer = self.u16()
            e.sub = self.u8()
            child()
        elif op in _BARE:
            pass
        elif op == ex.InstrumentationEvent:
            e.sub = self.u8()
            if e.sub == INLINE_EVENT:
                e.name = self.script_name()
        elif op == ex.AutoRtfmTransact:   # its body runs to an EX_AutoRtfmStopTransact, kept as the last child
            e.integer = self.i32()
            e.target = self.u32()
            while child() and e.children[-1].op != ex.AutoRtfmStopTransact:
                pass
        elif op == ex.AutoRtfmStopTransact:
            e.integer = self.i32()
            e.sub = self.u8()
        elif op in (ex.NothingInt32, ex.IntConst):
            e.integer = self.i32()
        elif op == ex.Let:
            e.pointer = self.u64()
            child() and child()
        elif op in _POINTER_CHILD:
            e.pointer = self.u64()
            child()
        elif op in _TWO_CHILDREN:
            child() and child()
        elif op in (ex.ClassContext, ex.Context, ex.ContextFailSilent):
            if child():
                e.target = self.u32()
                e.pointer = self.u64()
                child()
        elif op in (ex.VirtualFunction, ex.LocalVirtualFunction):
            e.name = self.script_name()
            until(ex.EndFunctionParms)
        elif op in (ex.FinalFunction, ex.LocalFinalFunction, ex.CallMath, ex.CallMulticastDelegate):
            e.pointer = self.u64()
            until(ex.EndFunctionParms)
        elif op == ex.FloatConst:
            e.values = [self.f32()]
        elif op == ex.DoubleConst:
            e.values = [self.f64()]
        elif op == ex.StringConst:
            e.text = self.ansi()
        elif op == ex.UnicodeStringConst:
            e.text = self.utf16()
        elif op in (ex.NameConst, ex.InstanceDelegate):
            e.name = self.script_name()
        elif op in (ex.RotationConst, ex.VectorConst):
            e.values = self.reals(e, 3)
        elif op == ex.Vector3fConst:
            e.values = [self.f32() for _ in range(3)]
        elif op == ex.TransformConst:
            e.values = self.reals(e, 10)
        elif op in (ex.ByteConst, ex.IntConstByte):
            e.integer = self.u8()
        elif op == ex.BitFieldConst:   # a bool member's value
            e.pointer = self.u64()
            e.integer = self.u8()
        elif op == ex.Int64Const:
            e.integer = self.i64()
        elif op == ex.UInt64Const:
            e.uinteger = self.u64()
        elif op == ex.TextConst:
            e.sub = self.u8()
            if e.sub == text.Empty:
                pass
            elif e.sub == text.Localized:
                child() and child() and child()
            elif e.sub in (text.Invariant, text.LiteralString):
                child()
            elif e.sub == text.StringTableEntry:
                e.pointer = self.u64()
                child() and child()
            elif not self.failed:
                self.fail(f'unknown text literal 0x{e.sub:02x} at +0x{e.offset:x}')
        elif op == ex.Cast:
            e.sub = self.u8()
            if e.sub not in CASTS:
                self.fail(f'unknown cast 0x{e.sub:02x} at +0x{e.offset:x}')
            else:
                child()
        elif op == ex.StructConst:
            e.pointer = self.u64()
            e.integer = self.i32()
            until(ex.EndStructConst)
        elif op == ex.SetArray:
            child() and until(ex.EndArray)
        elif op in (ex.SetSet, ex.SetMap):
            if child():
                e.integer = self.i32()
                until(ex.EndSet if op == ex.SetSet else ex.EndMap)
        elif op in (ex.ArrayConst, ex.SetConst):
            e.pointer = self.u64()
            e.integer = self.i32()
            until(ex.EndArrayConst if op == ex.ArrayConst else ex.EndSetConst)
        elif op == ex.MapConst:
            e.pointer = self.u64()
            e.pointer2 = self.u64()
            e.integer = self.i32()
            until(ex.EndMapConst)
        elif op == ex.BindDelegate:
            e.name = self.script_name()
            child() and child()
        elif op == ex.SwitchValue:
            cases = self.u16()
            e.target = self.u32()
            e.integer = cases
            if child():
                for _ in range(cases):
                    if self.failed or not child():
                        break
                    self.u32()   # offset of the next case
                    child()
                child()
        else:
            self.fail(f'unknown 0x{op:02x} at +0x{e.offset:x}')
            return False
        return not self.failed


_POINTER_ONLY = frozenset({ex.LocalVariable, ex.InstanceVariable, ex.DefaultVariable, ex.LocalOutVariable,
                           ex.ClassSparseDataVariable, ex.PropertyConst, ex.ObjectConst})
_ONE_CHILD = frozenset({ex.Return, ex.ComputedJump, ex.PopExecutionFlowIfNot, ex.InterfaceContext, ex.SoftObjectConst,
                        ex.ClearMulticastDelegate, ex.FieldPathConst, ex.AutoRtfmAbortIfNot})
_BARE = frozenset({ex.Nothing, ex.EndOfScript, ex.Self, ex.IntZero, ex.IntOne, ex.True_, ex.False_, ex.NoObject,
                   ex.NoInterface, ex.PopExecutionFlow, ex.Breakpoint, ex.WireTracepoint, ex.Tracepoint,
                   ex.EndParmValue, ex.DeprecatedOp4A, ex.AutoRtfmAbort})
_POINTER_CHILD = frozenset({ex.LetValueOnPersistentFrame, ex.StructMemberContext, ex.MetaCast, ex.DynamicCast,
                            ex.ObjToInterfaceCast, ex.CrossInterfaceCast, ex.InterfaceToObjCast})
_TWO_CHILDREN = frozenset({ex.LetBool, ex.LetObj, ex.LetWeakObjPtr, ex.LetDelegate, ex.LetMulticastDelegate,
                           ex.AddMulticastDelegate, ex.RemoveMulticastDelegate, ex.ArrayGetByRef})


# Statements after which the next one does not run: a return, a pop (to a pushed offset, or out), a goto,
# a computed goto (a latent action's resume, or the uber graph's dispatch) and the end.
_NO_FALL_THROUGH = frozenset({ex.Return, ex.PopExecutionFlow, ex.EndOfScript, ex.Jump, ex.ComputedJump})


def decode(code: bytes, start: int = 0, event: bool = False, wide: bool | None = True) -> Decoded:
    """Statements from `start` to EX_EndOfScript (or the end of the bytes). An event (an
    uber-graph entry) reads the statements reachable from `start`, in offset order: each
    goto, branch and push is followed, and a path ends at a return, pop, goto, computed goto
    or the end. wide: vector constants hold doubles (UE5), else floats (UE4); None: unknown."""
    code = bytes(code)
    out = Decoded()
    if start >= len(code):
        out.stopped = f'offset +0x{start:x} is past the end (+0x{len(code):x})'
        return out
    if event:
        return _reachable(code, start, wide)
    reader = Reader(code, start, wide)
    while not reader.done():
        e = Expr()
        if not reader.expression(e):
            out.stopped = reader.error
            break
        out.statements.append(e)
        if e.op == ex.EndOfScript:
            break
    return out


def _reachable(code: bytes, start: int, wide: bool | None) -> Decoded:
    out, seen, todo = Decoded(), {}, [start]
    while todo:
        at = todo.pop()
        while at not in seen:
            if at >= len(code):
                out.stopped = out.stopped or f'a path runs past the end (+0x{len(code):x})'
                break
            reader = Reader(code, at, wide)
            e = Expr()
            if not reader.expression(e):
                out.stopped = out.stopped or reader.error
                break
            seen[at] = e
            if e.op in (ex.Jump, ex.JumpIfNot, ex.PushExecutionFlow):
                todo.append(e.target)
            if e.op in _NO_FALL_THROUGH:
                break
            at = reader.at
    out.statements = [seen[at] for at in sorted(seen)]
    return out


@dataclass
class Operands:
    """What an expression tree refers to, for the caller to resolve."""
    properties: set[int] = field(default_factory=set)
    objects: set[int] = field(default_factory=set)   # functions, classes, structs and constants
    names: set[int] = field(default_factory=set)


_PROPERTY_OPS = frozenset({ex.LocalVariable, ex.InstanceVariable, ex.DefaultVariable, ex.LocalOutVariable,
                           ex.ClassSparseDataVariable, ex.PropertyConst, ex.LetValueOnPersistentFrame,
                           ex.StructMemberContext, ex.ArrayConst, ex.SetConst, ex.BitFieldConst})
_OBJECT_OPS = frozenset({ex.FinalFunction, ex.LocalFinalFunction, ex.CallMath, ex.CallMulticastDelegate, ex.ObjectConst,
                         ex.MetaCast, ex.DynamicCast, ex.ObjToInterfaceCast, ex.CrossInterfaceCast,
                         ex.InterfaceToObjCast, ex.StructConst})
_NAME_OPS = frozenset({ex.NameConst, ex.VirtualFunction, ex.LocalVirtualFunction, ex.InstanceDelegate, ex.BindDelegate})


def collect(e: Expr, out: Operands) -> Operands:
    """Adds what `e` and its children refer to into `out`; returns it."""
    op = e.op
    if op in _PROPERTY_OPS:
        out.properties.add(e.pointer)
    elif op == ex.MapConst:
        out.properties.update((e.pointer, e.pointer2))
    elif op in (ex.Let, ex.Context, ex.ContextFailSilent, ex.ClassContext):
        if e.pointer:
            out.properties.add(e.pointer)
    elif op in _OBJECT_OPS:
        out.objects.add(e.pointer)
    elif op == ex.TextConst:
        if e.pointer:
            out.objects.add(e.pointer)
    elif op in _NAME_OPS:
        out.names.add(e.name.index)
    elif op == ex.InstrumentationEvent and e.sub == INLINE_EVENT:
        out.names.add(e.name.index)
    for child in e.children:
        collect(child, out)
    return out


@dataclass
class Property:
    name: str
    type: str = ''


@dataclass
class Object:
    name: str
    owner: str = ''


@dataclass
class Symbols:
    """Resolved operands. Objects carry their outer's name."""
    properties: dict[int, Property] = field(default_factory=dict)
    objects: dict[int, Object] = field(default_factory=dict)
    names: dict[int, str] = field(default_factory=dict)


def _shortest(value: float, single: bool) -> str:
    """std::format("{}") of a float or double: the shortest round-trip digits, fixed or
    scientific (e+XX), whichever is shorter (fixed on a tie)."""
    if math.isnan(value):
        return '-nan' if math.copysign(1.0, value) < 0 else 'nan'
    if math.isinf(value):
        return '-inf' if value < 0 else 'inf'
    sign = '-' if math.copysign(1.0, value) < 0 else ''
    value = abs(value)
    if value == 0:
        return sign + '0'
    if single:
        packed = struct.pack('<f', value)
        for precision in range(1, 10):
            shown = f'{value:.{precision - 1}e}'
            if struct.pack('<f', float(shown)) == packed:
                break
    else:
        shown = f'{value:.16e}'
        for precision in range(1, 18):
            candidate = f'{value:.{precision - 1}e}'
            if float(candidate) == value:
                shown = candidate
                break
    mantissa, _, exponent = shown.partition('e')
    digits, power = mantissa.replace('.', '').rstrip('0') or '0', int(exponent)
    scientific = (digits[0] + ('.' + digits[1:] if len(digits) > 1 else '')
                  + f'e{"-" if power < 0 else "+"}{abs(power):02d}')
    if power >= 0:
        whole = digits[:power + 1].ljust(power + 1, '0')
        rest = digits[power + 1:]
        fixed = whole + ('.' + rest if rest else '')
    else:
        fixed = '0.' + '0' * (-power - 1) + digits
    return sign + (fixed if len(fixed) <= len(scientific) else scientific)


def real(value: float, single: bool) -> str:
    out = _shortest(value, single)
    if not any(c in out for c in '.einf'):
        out += '.0'
    return out


def quoted(text_: str) -> str:
    out = ['"']
    for c in text_:
        if c in '"\\':
            out.append('\\')
        if c == '\n':
            out.append('\\n')
            continue
        out.append(c)
    return ''.join(out) + '"'


# KismetMathLibrary functions of two arguments shown as operators: the name's part before
# the first underscore (Multiply_DoubleDouble, BooleanAND).
OPERATORS = {'Add': '+', 'Subtract': '-', 'Multiply': '*', 'Divide': '/', 'Percent': '%', 'Less': '<',
             'Greater': '>', 'LessEqual': '<=', 'GreaterEqual': '>=', 'EqualEqual': '==', 'NotEqual': '!=',
             'BooleanAND': '&&', 'BooleanOR': '||', 'BooleanXOR': '^', 'And': '&', 'Or': '|', 'Xor': '^'}
MATH_LIBRARY = 'KismetMathLibrary'


def operator(function: str) -> str:
    return OPERATORS.get(function.split('_', 1)[0], '')


def target(offset: int) -> str:
    return f'+0x{offset:x}'


class Printer:
    def __init__(self, symbols: Symbols):
        self.symbols = symbols

    def property(self, pointer: int) -> str:
        found = self.symbols.properties.get(pointer)
        return found.name if found is not None else f'prop@0x{pointer:x}'

    def object_name(self, pointer: int) -> str:
        if not pointer:
            return 'None'
        found = self.symbols.objects.get(pointer)
        return found.name if found is not None else f'obj@0x{pointer:x}'

    def function(self, pointer: int, owner: bool) -> str:
        found = self.symbols.objects.get(pointer)
        if found is None:
            return f'fn@0x{pointer:x}'
        if not owner or not found.owner:
            return found.name
        return f'{found.owner}.{found.name}'

    def name(self, name: ScriptName) -> str:
        found = self.symbols.names.get(name.index)
        out = found if found else f'#{name.index}'
        if name.number:
            out += f'_{name.number - 1}'
        return out

    def arguments(self, args) -> str:
        return ', '.join(self.text(arg) for arg in args)

    def list(self, items, open_: str, close: str) -> str:
        return open_ + self.arguments(items) + close

    def operand(self, e: Expr) -> str:
        """An operand of an operator: parenthesised when it is an operator itself."""
        shown = self.text(e)
        return f'({shown})' if self.is_operator(e) else shown

    def is_operator(self, e: Expr) -> bool:
        if e.op != ex.CallMath or len(e.children) != 2:
            return False
        found = self.symbols.objects.get(e.pointer)
        return found is not None and found.owner == MATH_LIBRARY and bool(operator(found.name))

    def condition(self, e: Expr) -> str:
        shown = self.text(e)
        return '!' + shown if ' ' not in shown else f'!({shown})'

    def member(self, e: Expr) -> str:
        """An expression in a context: calls name the function without its owner."""
        if e.op in (ex.FinalFunction, ex.LocalFinalFunction, ex.CallMath):
            return self.function(e.pointer, False) + self.list(e.children, '(', ')')
        return self.text(e)

    def text(self, e: Expr) -> str:
        c, op = e.children, e.op

        def at(i: int) -> str:
            return self.text(c[i]) if i < len(c) else '?'

        def first_condition() -> str:
            return self.condition(c[0]) if c else '?'

        def first_operand() -> str:
            return self.operand(c[0]) if c else '?'

        def value(i: int, single: bool = False) -> str:
            return real(e.values[i] if i < len(e.values) else 0.0, single)

        if op in (ex.LocalVariable, ex.InstanceVariable, ex.LocalOutVariable, ex.ClassSparseDataVariable):
            return self.property(e.pointer)
        if op == ex.DefaultVariable:
            return 'default.' + self.property(e.pointer)
        if op == ex.PropertyConst:
            return 'property ' + self.property(e.pointer)
        if op == ex.Return:
            return 'return' if not c or c[0].op == ex.Nothing else 'return ' + at(0)
        if op == ex.Jump:
            return 'goto ' + target(e.target)
        if op == ex.JumpIfNot:
            return f'if {first_condition()} goto {target(e.target)}'
        if op == ex.Skip:
            return f'skip {target(e.target)} {at(0)}'
        if op == ex.Assert:
            return f'assert({at(0)})'
        if op == ex.Nothing:
            return 'nop'
        if op == ex.NothingInt32:
            return f'nop {e.integer}'
        if op in (ex.Let, ex.LetBool, ex.LetObj, ex.LetWeakObjPtr, ex.LetDelegate, ex.LetMulticastDelegate):
            return f'{at(0)} = {at(1)}'
        if op == ex.LetValueOnPersistentFrame:
            return f'{self.property(e.pointer)} = {at(0)}'
        if op == ex.AddMulticastDelegate:
            return f'{at(0)} += {at(1)}'
        if op == ex.RemoveMulticastDelegate:
            return f'{at(0)} -= {at(1)}'
        if op == ex.ClearMulticastDelegate:
            return at(0) + '.Clear()'
        if op in (ex.ClassContext, ex.Context, ex.ContextFailSilent):
            return first_operand() + '.' + (self.member(c[1]) if len(c) > 1 else '?')
        if op == ex.InterfaceContext:
            return at(0)
        if op == ex.StructMemberContext:
            return first_operand() + '.' + self.property(e.pointer)
        if op in (ex.VirtualFunction, ex.LocalVirtualFunction):
            return self.name(e.name) + self.list(c, '(', ')')
        if op in (ex.FinalFunction, ex.LocalFinalFunction):
            return self.function(e.pointer, True) + self.list(c, '(', ')')
        if op == ex.CallMath:
            if self.is_operator(e):
                return f'{self.operand(c[0])} {operator(self.symbols.objects[e.pointer].name)} {self.operand(c[1])}'
            if len(c) == 1:
                found = self.symbols.objects.get(e.pointer)
                if found is not None and found.owner == MATH_LIBRARY and found.name == 'Not_PreBool':
                    return self.condition(c[0])
            return self.function(e.pointer, True) + self.list(c, '(', ')')
        if op == ex.CallMulticastDelegate:
            return first_operand() + '.Broadcast' + self.list(c[1:], '(', ')')
        if op == ex.Self:
            return 'self'
        if op == ex.IntZero:
            return '0'
        if op == ex.IntOne:
            return '1'
        if op == ex.True_:
            return 'true'
        if op == ex.BitFieldConst:
            return 'true' if e.integer else 'false'
        if op == ex.False_:
            return 'false'
        if op in (ex.NoObject, ex.NoInterface):
            return 'None'
        if op in (ex.IntConst, ex.ByteConst, ex.IntConstByte, ex.Int64Const):
            return str(e.integer)
        if op == ex.UInt64Const:
            return str(e.uinteger)
        if op == ex.FloatConst:
            return value(0, True)
        if op == ex.DoubleConst:
            return value(0)
        if op in (ex.StringConst, ex.UnicodeStringConst):
            return quoted(e.text)
        if op == ex.NameConst:
            return f"'{self.name(e.name)}'"
        if op == ex.ObjectConst:
            return self.object_name(e.pointer)
        if op == ex.SoftObjectConst:
            return 'soft ' + at(0)
        if op == ex.SkipOffsetConst:
            return target(e.target)
        if op in (ex.VectorConst, ex.Vector3fConst):
            single = op == ex.Vector3fConst or e.sub == 1
            return f'Vector({value(0, single)}, {value(1, single)}, {value(2, single)})'
        if op == ex.RotationConst:
            return f'Rotator({value(0, e.sub == 1)}, {value(1, e.sub == 1)}, {value(2, e.sub == 1)})'
        if op == ex.TransformConst:
            return 'Transform(' + ', '.join(value(i, e.sub == 1) for i in range(10)) + ')'
        if op == ex.TextConst:
            if e.sub == text.Empty:
                return 'Text()'
            if e.sub == text.StringTableEntry:
                return f'Text({self.object_name(e.pointer)}, {self.arguments(c)})'
            return f'Text({self.arguments(c)})'
        if op == ex.Cast:
            if e.sub == cast.DoubleToFloat:
                return f'float({at(0)})'
            if e.sub == cast.FloatToDouble:
                return f'double({at(0)})'
            if e.sub in (cast.ObjectToBool, cast.InterfaceToBool, cast.ObjectToBool4, cast.InterfaceToBool4):
                return f'bool({at(0)})'
            return f'interface({at(0)})'
        if op == ex.MetaCast:
            return f'CastClass<{self.object_name(e.pointer)}>({at(0)})'
        if op in (ex.DynamicCast, ex.ObjToInterfaceCast, ex.CrossInterfaceCast, ex.InterfaceToObjCast):
            return f'Cast<{self.object_name(e.pointer)}>({at(0)})'
        if op == ex.StructConst:
            return self.object_name(e.pointer) + self.list(c, '{', '}')
        if op == ex.SetArray:
            return f'{at(0)} = ' + self.list(c[1:], '[', ']')
        if op == ex.SetSet:
            return f'{at(0)} = ' + self.list(c[1:], '{', '}')
        if op == ex.SetMap:
            pairs = [f'{self.text(c[i])}: {self.text(c[i + 1])}' for i in range(1, len(c) - 1, 2)]
            return f'{at(0)} = {{' + ', '.join(pairs) + '}'
        if op == ex.ArrayConst:
            return self.list(c, '[', ']')
        if op == ex.SetConst:
            return self.list(c, '{', '}')
        if op == ex.MapConst:
            pairs = [f'{self.text(c[i])}: {self.text(c[i + 1])}' for i in range(0, len(c) - 1, 2)]
            return '{' + ', '.join(pairs) + '}'
        if op == ex.ArrayGetByRef:
            return self.operand(c[0] if c else Expr()) + f'[{at(1)}]'
        if op == ex.SwitchValue:
            # Children: the index, a value and result per case, the default.
            out, i, n = f'switch({at(0)}) {{', 1, 0
            while n < e.integer and i + 1 < len(c):
                out += f'{self.text(c[i])}: {self.text(c[i + 1])}; '
                n, i = n + 1, i + 2
            return out + f'default: {at(i)}}}'
        if op == ex.InstanceDelegate:
            return f"delegate '{self.name(e.name)}'"
        if op == ex.BindDelegate:
            return f"{at(0)} = Bind({at(1)}, '{self.name(e.name)}')"
        if op == ex.PushExecutionFlow:
            return 'push ' + target(e.target)
        if op == ex.PopExecutionFlow:
            return 'pop'
        if op == ex.PopExecutionFlowIfNot:
            return f'if {first_condition()} pop'
        if op == ex.ComputedJump:
            return 'goto ' + at(0)
        if op == ex.EndOfScript:
            return 'end'
        if op == ex.Breakpoint:
            return 'breakpoint'
        if op == ex.Tracepoint:
            return 'tracepoint'
        if op == ex.WireTracepoint:
            return 'wire tracepoint'
        if op == ex.EndParmValue:
            return 'end parm value'
        if op == ex.DeprecatedOp4A:
            return 'nop 4a'
        if op == ex.FieldPathConst:
            return 'field ' + at(0)
        if op == ex.InstrumentationEvent:
            return f"instrument inline '{self.name(e.name)}'" if e.sub == INLINE_EVENT else f'instrument {e.sub}'
        if op == ex.AutoRtfmTransact:
            body = c if not c or c[-1].op != ex.AutoRtfmStopTransact else c[:-1]
            return f'transact {e.integer} {{' + self.arguments(body) + '}'
        if op == ex.AutoRtfmStopTransact:
            return f'stop transact {e.integer} mode {e.sub}'
        if op == ex.AutoRtfmAbortIfNot:
            return f'if {first_condition()} abort transact'
        if op == ex.AutoRtfmAbort:
            return 'abort transact'
        return f'op 0x{op:02x}'


def render(statement: Expr, symbols: Symbols) -> str:
    """A statement as text, e.g. "Speed = Vehicle.GetSpeedKPH()" or "if !(A > B) goto +0x58"."""
    return Printer(symbols).text(statement)


def op_name(op: int) -> str:
    """The opcode's Script.h name without its EX_ prefix ("" for one not decoded)."""
    return NAMES.get(op, '')


def entries(e: Expr, ubergraph: int, out: list[int]) -> list[int]:
    """Uber-graph entries in an event stub: calls of `ubergraph` whose first argument is an
    integer constant (the entry offset). Adds them to `out`; returns it."""
    call = e.op in (ex.FinalFunction, ex.LocalFinalFunction)
    first = e.children[0] if e.children else None
    if call and e.pointer == ubergraph and first is not None and first.op == ex.IntConst and first.integer >= 0:
        out.append(first.integer)
    for child in e.children:
        entries(child, ubergraph, out)
    return out
