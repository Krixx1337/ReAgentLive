# A new Unreal game: the game thread and layout groups

## First checks

- `targets`, then `unreal.draw_find()` and, once armed as the
  host notes allow, `lua_read{file = 'lua/selftest.lua'}`: one read-only
  check per op group, and the known-answer call
  (`KismetMathLibrary.Add_IntInt` 2 + 3 = 5). Trust engine calls only
  after it passes in this game.
- `draw_find` checks only that entry 4 is the game's own code. When the
  armed tick never runs or the game misbehaves after arming, `draw.off()`
  and `disasm` entry 4 with `whole`: a large function naming
  `CanvasObject` and `DebugCanvasObject` is `UGameViewportClient::Draw`;
  anything else: leave it off and report what it is. Every entry and the
  table itself lie in the game's image; entry 2 is often an empty
  function.
- Ask the user once to test the host's stop: it must put back what arming
  replaced.

## A layout group off

`targets` names it; `ue.layout().groups` says which check failed. The
agent cannot load other offsets: the group's ops stay off. Say so, answer
with what still works (`mem.*`, other groups), and when a value needs the
group, read it by hand with `ue.read` / `mem.*` at offsets you proved:

- **A candidate counts only when every sample agrees:** two known objects
  per member at least, from different classes. More than one offset fits:
  add samples until one is left. Names may be hashed: confirm by structure
  (counts, sizes, cast flags, pointer targets).
- Query each name index with its own `ue.name`: a garbage index tells
  you nothing about its neighbours.
- Compare again after a level change: a value that moved is no engine
  offset. Report the offsets with their evidence for the agent's owner.

## Known answers per group

Stock UE5 offsets are what the check tried; compare candidates near them.

- **Engine version:** `unreal.engine_version()` (the branch text in the
  image, then the `FEngineVersion` static naming it; `sdk_dump`'s globals
  row keeps it); by hand, `++UE5+Release-5.x` in the image (often UTF-16:
  search both). 4.25 and later use `FField`/`FProperty`;
  before 5.6 enum names are `{FName, int64}` pairs, from 5.6 two arrays and
  a count; `FName` is 8 bytes unless case-preserving (16).
- **struct:** `SuperStruct`: `Struct` → `Field`, `Class` → `Struct`.
  `Size`: `Color` 0x4, `Guid` 0x10, `Transform` 0x60 (doubles).
  `ChildProperties` of `Vector` → an `FField` named `X` (`Guid`: `A`);
  hashed names: a field whose `Owner` is the struct. `Children` of
  `PlayerController` → a `UFunction`. `Script`: a Blueprint function's
  byte `TArray` (count > 0).
- **field:** `FField.ClassPrivate` → an `FFieldClass` named
  `FloatProperty`/`DoubleProperty` (`Vector.X`); `Owner` has bit 0 set (a
  `UObject` owner); `Next`: `X` → `Y` → `Z` → null; `FFieldClass.CastFlags`
  holds its own id bit (`ByteProperty` 0x40, `IntProperty` 0x80) plus its
  parents' (`Field` 0x1, `Property` 0x8000).
- **property:** `Offset`: `Color` `B` 0, `G` 1; `Guid.C` 8; `Vector` 0, 8,
  16. `ElementSize`: `Guid.A` 4, `Vector.X` 8. Every member of `Guid`,
  `Color`, `Vector` has flags 0x200, 0x1000000 and 0x40000000. Hashed
  names: offsets distinct and within the struct's `Size`.
- **typed:** `FBoolProperty`'s four bytes after `FProperty`: over core
  classes' bools, `FieldSize` 1, `ByteOffset` < 8, one-bit `ByteMask`,
  `FieldMask` equal to it (bitfield) or 0xFF (native bool). Struct,
  inner, element and key pointers right after `FProperty`;
  `Controller.Pawn` → class `Pawn`; `Actor.Role` → `ENetRole`.
- **class:** `CastFlags` of `Class` hold `Field | Struct | Class`;
  `ClassDefaultObject`: `Object` → `Default__Object` (0x28 to 0x200).
  `Interfaces`: `{UClass*, int32 offset, bool}` entries, each class a
  `UInterface` subclass, each offset inside the class's `Size`.
- **function:** `PlayerController:WasInputKeyJustPressed` flags hold at
  least 0x54020401; `KismetMathLibrary:Add_IntInt` `ParmsSize` 12,
  `ReturnValueOffset` 8 (0xFFFF: none); `ExecFunction` points into the
  main module's code.
- **table:** `RowMap` after `RowStruct`: a sparse set of `{FName, uint8*}`.
- **call:** the `UObject` vtable slot whose code tests `FunctionFlags`
  against `FUNC_Native` (0x400) early: ProcessEvent. A wrong call
  crashes, so this needs code evidence, never a data guess.
