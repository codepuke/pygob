# PROGRESS.md

Working log for `pygob`. Claude Code reads this at the start of each session and updates it before ending work. The human may edit this file too — Claude should respect external edits and merge them in.

**Rules for Claude:**
- Read this file first, every session.
- Before ending a session, update "Current state" and add a session handoff entry.
- If you discover work that doesn't fit the current task, add it under "Discovered work" rather than doing it.

---

## Current state

**Status:** Decoder and encoder complete; wire-format fixes ported from the gobspect bug sweep (2026-12-11).
**Last session:** 2026-12-11 (Session 1 of this log) — nested interface values, corrupt-stream hardening, EndOfStreamError. See the handoff entry below.
**Branch:** main (commits not pushed; the lead reviews and pushes).

**Next session:** Pick from "Discovered work".

---

## Discovered work

### 1. The encoder cannot encode recursive schemas
`Encoder._emit_type_definition` pre-emits a schema's field types before assigning its own ID, so a schema that refers to itself (`type Node struct { Next *Node }`, which the decoder now produces from Go streams) recurses until `RecursionError`, which escapes `encode()`. Decoded linked lists and trees therefore cannot be re-encoded. Fix: assign the ID before emitting field types (Go sends the outer type first, then its fields). Related: `Schema.__eq__` recurses forever comparing two distinct self-referential schemas (`__repr__` is already guarded).

### 2. Struct-keyed maps cannot be decoded
Go allows `map[Point]T`; pygob decodes the key to a `GobStruct`, which is unhashable, so decoding raises `GobDecodeError("map key of type GobStruct is not hashable")` (before 2026-12-11 it raised `TypeError`). Needs a hashable key representation (e.g. a frozen struct or a tuple), which is a design decision.

### 3. Strings with invalid UTF-8 are rejected
A Go `string` may hold any bytes; pygob decodes strings as UTF-8 and now raises `GobDecodeError` for invalid sequences (it used to raise `UnicodeDecodeError`). Decoding with `errors="surrogateescape"` (and encoding the same way) would round-trip them; it changes what users see, so it needs a decision.

### 4. Encoder interface support is struct-only
Interface values may hold only a `GobStruct` or `@gobstruct` instance; Go also puts ints, strings, slices and maps in interfaces (the decoder handles all of them). `Encoder.encode_interface()` encodes a plain top-level struct, not a top-level interface value (type id 8) as Go's `enc.Encode(&x)` does.

### 5. README interface example passes a plain dict
README "Interface values" encodes `{"Name": "box", "Value": {"X": 10, "Y": 20}}`; the encoder rejects a plain dict as an interface value ("must be a GobStruct or @gobstruct dataclass"). The docs/06 page and the `interface-values` snippet are correct.

### 6. CLAUDE.md misstates Go's firstUserId
CLAUDE.md says user type IDs start at 65 "(Go's firstUserId constant)". Go's `const firstUserId = 64`, and its decoder rejects definitions below 64; pygob's decoder now does too. The encoder's start at 65 is harmless.

---

## Decisions log

- **2026-12-11 — `EndOfStreamError` subclasses `GobDecodeError`.** Existing read-until-exhausted loops (`except GobDecodeError`) keep terminating; new code catches `EndOfStreamError` to tell a finished stream from a truncated one. gobts's `EndOfStreamError` extends `GobError` instead; pygob keeps the subclass for backward compatibility.
- **2026-12-11 — Only a cut where a value ends is a clean end.** That includes the cut between a top-level interface's definition message and its continuation message, where encoding/gob's `Decode` returns a bare `io.EOF` (its nested `decodeTypeSequence` starts with `firstMessage = true`). pygob, like gobspect, reports that as truncation.
- **2026-12-11 — Nesting bound.** `Decoder(max_depth=10_000)` matches gobspect; Python's recursion limit binds first (about 400-500 levels at the default 1,000), and the `RecursionError` is converted to `GobDecodeError` in `decode()`. The decoder stays recursive; an iterative rewrite was not worth it.
- **2026-12-11 — Integers wider than 64 bits stay accepted.** They are a documented pygob extension (docs/08). The decoder still rejects them where they cannot mean anything: message lengths (over 8 bytes), floats (over 64 bits), type IDs (outside int32).
- **2026-12-11 — Struct end, element start.** As in encoding/gob, the end of a message ends a struct even without its 0 terminator. But no element of a slice, array or map may start at the end of a message (no encoder writes one there), which bounds elements by bytes even for empty structs.
- **2026-12-11 — Stricter than Go on wireTypes.** A wireType must define exactly one type; Go silently picks one of several. No encoder writes more than one.
- **2026-12-11 — The encoder sends definitions ahead, not inline.** Go writes a new concrete type's definition inside the value and splits the value across messages or chunks. pygob instead sends every definition the value needs as its own message before the value message (which it writes only once complete). Go's decoder accepts any number of definitions before a value, so the output is valid gob and an interface value's byte count is exact.
- **2026-12-11 — Codec failures are decode errors.** An exception other than `GobError` from a registered codec surfaces as `GobDecodeError` with the original chained as `__cause__`.

---

## Session handoff template

### YYYY-MM-DD (Session N)
**Summary:** one paragraph.
**Done:** commits.
**Left:** anything unfinished.

---

### 2026-12-11 (Session 1)

**Summary:** Ported the wire-format fixes from gobspect's 2026-12 bug sweep. The decoder failed on any interface whose concrete type the stream had not yet defined when that interface was nested inside another (`field index 9 out of range for struct 'Outer'` on Go's `Outer{I: Inner{J: Leaf{}}}`), silently dropped struct fields after a top-level interface, rejected top-level interface values (type id 8), and raised `RecursionError` on recursive types such as a linked list. It now decodes every value in place on one cursor that follows continuation messages and skips inline chunk lengths, as encoding/gob does. It also rejects type IDs outside int32, reserved or repeated definitions, malformed wireTypes, out-of-range field deltas, forged counts and lengths (no up-front allocation; message bodies read in chunks; 1 GiB message limit), and bounds nesting (`max_depth`, plus `RecursionError` → `GobDecodeError`). A clean end of stream raises the new `EndOfStreamError`; truncation anywhere else raises plain `GobDecodeError`. The encoder repeated a concrete type's definition on every use and sent the value in a later message, which Go rejected (`duplicate type received`) for nested interfaces and for any interface field followed by another set field; it now sends definitions ahead as messages of their own and encodes interface elements of slices and maps too.

**Done:**
- `45ccaca` Decode and encode interface values the way encoding/gob does
- `64f78d4` Add Go fixtures and tests for nested interfaces and corrupt streams
- `d1177fb` Cross-check nested interface encoding against encoding/gob
- `7b065ab` Document EndOfStreamError, decoding limits and nested interfaces
- this file

New fixtures (generated by `tests/generate_testdata.go`, deterministic; existing fixtures unchanged): `interface_nested`, `interface_nested_deep`, `interface_nested_collections`, `interface_top_level`, `recursive_types`, with "stream" sidecars holding what encoding/gob decodes. New `go_verify` case `outer_stream`. Suite: 787 passed (`uv run pytest`), about 3 s.

**Left:** "Discovered work" items 1-6.
