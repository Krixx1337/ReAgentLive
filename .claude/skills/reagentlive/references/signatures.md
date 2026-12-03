# Signatures

## Two ways, never mixed up

- **A labels file's names:** `labels_sign` after naming (one fixed loop;
  never extend it for a failure). A name it leaves `unsigned`, or one
  `labels_port` lists `missing` once found again, gets a hand-made
  signature (below) in its row's `sig` (`{pattern, offset}` or `{pattern,
  resolve}`); check it yourself with `sig_check pattern=… expect=<addr>`
  (plus its `offset` or `resolve`): nothing re-checks it later. A failed row carries
  `sig_failed` and later calls skip it: rerun freely, `retry` redoes them;
  delete the mark when you write a hand-made `sig`. A new build gets its
  port by itself (host labels on): the first code call on it runs
  `labels_port` once and says so in a notice. `rl.finish` writes only
  names that signed.
- **Everything else** (a host's runtime patterns): made as below, checked
  with `sig_check`.

## Making one

1. Read the function with bytes (`disasm` for instruction boundaries,
   `sig_bytes` at a boundary for both pattern forms, or the static tool).
2. Wildcard what moves with every build: relative call and jump targets,
   RIP-relative displacements, absolute addresses. Keep ordinary
   constants; wildcard struct offsets and stack slots only when it should
   survive a recompile that moves fields.
3. Whole instructions only; check the decoded length covers the pattern.
4. Function openings repeat: when the start is not unique, begin at a
   later instruction and record `offset`.
5. Still not unique: sign an instruction that references the target (a
   caller, or code loading the global) with `resolve` `"next,field"`: an
   `E8 rel32` call at match offset C is next C+5, field C+1 (`"5,1"` at
   0); `lea reg, [rip+d]` at C is C+7, C+3. `xrefs` of the entry finds
   such callers.
6. `sig_check` with `expect` after every attempt and act on what it
   reports: mismatches, where it diverges or turns unique (the extra bytes
   must be ones you would keep fixed), a fixed field holding an address
   (wildcard it). Try several candidates in one `file`, each line with a
   `name` the result echoes. A pattern holds up to 1024 bytes.
7. Prefer the shortest unique pattern, then the most fixed bytes.
