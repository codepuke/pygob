# PROGRESS.md

Working log for `pygob`. Claude Code reads this at the start of each session and updates it before ending work. The human may edit this file too — Claude should respect external edits and merge them in.

**Rules for Claude:**
- Read this file first, every session.
- Before ending a session, update "Current state" and add a session handoff entry.
- If you discover work that doesn't fit the current task, add it under "Discovered work" rather than doing it.

---

## Current state

**Status:** Ready for v0.1.0. Cross-port decisions D1-D7, D9 and D10 implemented (2026-12-11); CHANGELOG.md has the v0.1.0 entry. Not tagged: the lead tags and releases.
**Last session:** 2026-12-11 (Session 2) — the cross-port decisions. See the handoff entry below.
**Branch:** main (commits not pushed; the lead reviews and pushes).

**Next session:** Pick from the open items in "Discovered work" (7 onward).

---

## Discovered work

### 1. RESOLVED (`395dc3e`, D5) The encoder cannot encode recursive schemas
Resolved: a struct's ID is assigned before its fields' types are sent, as in Go, and `Schema.__eq__` is cycle-safe; linked lists, trees and mutually recursive types encode and Go decodes them.

`Encoder._emit_type_definition` pre-emits a schema's field types before assigning its own ID, so a schema that refers to itself (`type Node struct { Next *Node }`, which the decoder now produces from Go streams) recurses until `RecursionError`, which escapes `encode()`. Decoded linked lists and trees therefore cannot be re-encoded. Fix: assign the ID before emitting field types (Go sends the outer type first, then its fields). Related: `Schema.__eq__` recurses forever comparing two distinct self-referential schemas (`__repr__` is already guarded).

### 2. RESOLVED (`e58e317`, D4) Struct-keyed maps cannot be decoded
Resolved: map keys decode hashable (struct → `FrozenGobStruct`, array → `tuple`, marshaler → `GobEncoded`), at any depth and inside interface keys.

Go allows `map[Point]T`; pygob decodes the key to a `GobStruct`, which is unhashable, so decoding raises `GobDecodeError("map key of type GobStruct is not hashable")` (before 2026-12-11 it raised `TypeError`). Needs a hashable key representation (e.g. a frozen struct or a tuple), which is a design decision.

### 3. RESOLVED (`44795ff`, D3) Strings with invalid UTF-8 are rejected
Resolved: still strict by default, with an error naming `string_errors`; `"surrogateescape"` round-trips any bytes (the encoder always encodes with it), `"replace"` uses U+FFFD.

A Go `string` may hold any bytes; pygob decodes strings as UTF-8 and now raises `GobDecodeError` for invalid sequences (it used to raise `UnicodeDecodeError`). Decoding with `errors="surrogateescape"` (and encoding the same way) would round-trip them; it changes what users see, so it needs a decision.

### 4. RESOLVED (`80b3f37`, D2) Encoder interface support is struct-only
Resolved: `GobInterface(go_name, wire_type, value)` puts any value in an interface and writes a top-level interface value (type ID 8) at the top level; `encode_interface()` is gone.

Interface values may hold only a `GobStruct` or `@gobstruct` instance; Go also puts ints, strings, slices and maps in interfaces (the decoder handles all of them). `Encoder.encode_interface()` encodes a plain top-level struct, not a top-level interface value (type id 8) as Go's `enc.Encode(&x)` does.

### 5. RESOLVED (`2595828`, D9) README interface example passes a plain dict
Resolved: the example passes a `GobStruct`, checked against Go.

README "Interface values" encodes `{"Name": "box", "Value": {"X": 10, "Y": 20}}`; the encoder rejects a plain dict as an interface value ("must be a GobStruct or @gobstruct dataclass"). The docs/06 page and the `interface-values` snippet are correct.

### 6. RESOLVED (`2595828`, D9) CLAUDE.md misstates Go's firstUserId
Resolved: CLAUDE.md, README, PRD.md (since deleted) and `wire.py` say 64, and why pygob's 65 is harmless.

CLAUDE.md says user type IDs start at 65 "(Go's firstUserId constant)". Go's `const firstUserId = 64`, and its decoder rejects definitions below 64; pygob's decoder now does too. The encoder's start at 65 is harmless.

### 7. A collection that contains itself cannot be re-encoded
Go's `type S []S` (or a map of itself) decodes, but with no struct in the loop the decoded `SliceOf` refers to the recursion by the source stream's type ID, which means nothing to another stream, so encoding raises `GobEncodeError` (documented in docs/08). Fixing it needs a descriptor that can refer to itself, such as a named `SliceOf`.

### 8. Decoded interface values lose their Go type name
The decoder returns the plain value, so a decoded struct whose interface field held an `int` (or an unregistered struct) cannot be re-encoded without wrapping the value in `GobInterface` again (documented). An opt-in decoder mode that returns `GobInterface` for interface values would make that round trip lossless; it changes what users see, so it needs a decision.

### 9. The zero-value budget can refuse very sparse wide data
With 64 slots per byte, a struct value must average at least one byte per 64 declared fields once the first 1 Mi slots are spent. 100,000 values of a 300-field struct with one small field set (about 4 bytes each) exceed it. Each slot also costs about 45 bytes of memory in Python, so the worst case is about 3 KB per input byte: linear, as intended, but large. The constants are shared across ports (D1); revisit only together.

### 10. `Typing :: Typed` without `py.typed`
`pyproject.toml` claims `Typing :: Typed`, but the wheel ships no `py.typed` marker, so type checkers ignore pygob's annotations. mypy (not configured for the project) reports 9 errors in `encoder.py` and `types.py`, mostly field-descriptor parameters annotated `int | Schema` that take every descriptor; ruff is not configured either. Fix the annotations, then add the marker.

---

## Decisions log

- **2026-12-11 — `EndOfStreamError` subclasses `GobDecodeError`.** Existing read-until-exhausted loops (`except GobDecodeError`) keep terminating; new code catches `EndOfStreamError` to tell a finished stream from a truncated one. gobts's `EndOfStreamError` extends `GobError` instead; pygob keeps the subclass for backward compatibility.
- **2026-12-11 — Only a cut where a value ends is a clean end.** That includes the cut between a top-level interface's definition message and its continuation message, where encoding/gob's `Decode` returns a bare `io.EOF` (its nested `decodeTypeSequence` starts with `firstMessage = true`). pygob, like gobspect, reports that as truncation.
- **2026-12-11 — Nesting bound.** `Decoder(max_depth=10_000)` matches gobspect; Python's recursion limit binds first (about 400-500 levels at the default 1,000), and the `RecursionError` is converted to `GobDecodeError` in `decode()`. The decoder stays recursive; an iterative rewrite was not worth it.
- **2026-12-11 — Integers wider than 64 bits stay accepted.** They are a documented pygob extension (docs/08). The decoder still rejects them where they cannot mean anything: message lengths (over 8 bytes), floats (over 64 bits), type IDs (outside int32).
- **2026-12-11 — Struct end, element start.** As in encoding/gob, the end of a message ends a struct even without its 0 terminator. But no element of a slice, array or map may start at the end of a message (no encoder writes one there), which bounds elements by bytes even for empty structs.
- **2026-12-11 — Stricter than Go on wireTypes.** A wireType must define exactly one type; Go silently picks one of several. No encoder writes more than one.
- **2026-12-11 — The encoder sends definitions ahead, not inline.** Go writes a new concrete type's definition inside the value and splits the value across messages or chunks. pygob instead sends every definition the value needs as its own message before the value message (which it writes only once complete). Go's decoder accepts any number of definitions before a value, so the output is valid gob and an interface value's byte count is exact.
- **2026-12-11 (S2) — D4: only keys are frozen.** Map keys decode in hashable form at any depth; structs elsewhere, including a map's values, stay `GobStruct`. A key holding a slice or a map (which Go forbids) is a `GobDecodeError`. A frozen struct's array field that was not sent is `()`, the zero list turned into a tuple. `FrozenGobStruct` and `GobStruct` are siblings under `GobStructBase` and compare equal on type name and fields.
- **2026-12-11 (S2) — D3: strict by default.** `string_errors="replace"` can collapse distinct keys (documented with the other collapses); the encoder always encodes with `surrogateescape`, and a lone surrogate no byte escapes to is a `GobEncodeError`.
- **2026-12-11 (S2) — D1: the budget counts message bodies.** "64 × its byte length" is taken as the body length, without the length prefix, for every message, type definitions included; definitions inside an interface value are part of their message. pygob has no rollback after an incomplete value, so nothing restores the budget. A zero template is cached only once every field type is defined.
- **2026-12-11 (S2) — D2: names are the caller's.** `GobInterface` does not guess Go names from Python types (an `int` could be `int`, `int64` or `time.Duration`); a bare scalar in an interface is a `GobEncodeError` that shows the wrapper. A non-struct value inside an interface is written as a singleton (delta 0, then the value, zero or not), as Go's `encodeSingle` does. `encode_interface()` was removed outright: nothing was ever released.
- **2026-12-11 (S2) — D7: the time codec is exact.** It accepts exactly Go's version 1 (15 bytes) and version 2 (16 bytes) encodings; offset -60 minutes means UTC as in Go. A well-formed time Python cannot hold (offset of 24 h or more, year outside 1-9999, nanoseconds out of range) stays a `GobEncoded`, via `Unrepresentable`, which custom codecs may raise too.
- **2026-12-11 (S2) — D10: Go module under `tests/`.** Module `github.com/codepuke/pygob/tests`, `go 1.21` kept; commands run with `go -C tests`. Install docs use git URLs at the tag; the wheel and sdist are built for the release but nothing is published.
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

---

### 2026-12-11 (Session 2)

**Summary:** Implemented the cross-port decisions for pygob, in the order D9, D5, D7, D4, D3, D1, D2, D6, D10. Map fixtures are generated sorted and deterministic, and Go's firstUserId (64) is stated correctly (D9). The encoder handles recursive types (D5). Marshaler values round-trip: `GobEncoded` has a kind and is written verbatim, decoded schemas use `Marshaler(name, kind)` fields, and the time codec is exact, with `Unrepresentable` for times Python cannot hold (D7). Composite map keys decode hashable via `FrozenGobStruct` and tuples (D4). `string_errors` handles strings that are not UTF-8 (D3). A zero-value budget bounds decoding work by bytes read, with per-type zero templates (D1). `GobInterface` encodes any value into an interface and top-level interface values (D2). Nil interface map keys are checked against Go both ways (D6). CHANGELOG.md, git-URL install docs and the Go module under `tests/` prepare v0.1.0 (D10). D8 is not a pygob item.

**Done:**
- `2595828` Generate map fixtures deterministically; correct firstUserId (D9)
- `395dc3e` Encode recursive types: assign a struct's ID before its fields' (D5)
- `8d1a8b6` Round-trip marshaler values; make the time codec exact (D7)
- `e58e317` Decode composite map keys in hashable form (D4)
- `44795ff` Add string_errors for strings that are not valid UTF-8 (D3)
- `4233937` Bound zero values by a budget earned from bytes read (D1)
- `80b3f37` Encode any value in an interface with GobInterface (D2)
- `10c0f05` Round-trip nil interface map keys with Go (D6)
- `fcaa805` Prepare v0.1.0: changelog, git installs, Go module under tests (D10)
- `a63afd8` Fix type-check and lint findings introduced by D7, D4 and D3
- `ae2f0f1` Say that decoded interface values drop their Go type name (D2)
- this file

New fixtures (generated, deterministic; existing fixtures unchanged): `marshaler_events`, `map_struct_key`, `map_unnamed_struct_key`, `map_array_key`, `map_uuid_key`, `map_time_key`, `map_interface_key`, `map_invalid_utf8_keys`, `map_nil_interface_key`. New `go_verify` cases: `node_stream`, `tree_stream`, `ping_stream`, `event_stream`, `map_string_int_quoted`, the six `map_*_key` cases, `container_stream`, `any_stream`, `map_any_int`. New test files: `test_marshalers.py`, `test_map_keys.py`, `test_strings.py`, `test_interfaces.py`. Suite: 920 passed (`uv run pytest`), about 6 s. Release assets (wheel and sdist, from `uv build`) are in the session scratchpad, smoke-tested from scratch venvs: the wheel, the sdist, `pip install git+file://<clone>@v0.1.0` and `uv add git+file://<clone> --tag v0.1.0` (a throwaway clone tagged locally; this repo is not tagged), and `@main`.

**Left:** "Discovered work" items 7-10. Tag, push and release are the lead's.
