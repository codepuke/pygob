# PROGRESS.md

Working log for `pygob`. Claude Code reads this at the start of each session and updates it before ending work. The human may edit this file too — Claude should respect external edits and merge them in.

**Rules for Claude:**
- Read this file first, every session.
- Before ending a session, update "Current state" and add a session handoff entry.
- If you discover work that doesn't fit the current task, add it under "Discovered work" rather than doing it.

---

## Current state

**Status:** Ready for v0.2.0. Round-3 rulings (N1, N2, N4, N5, N8, N10; N3 closed without code) and the round-4 rulings (S1-S9, S11, S12, S14, T13 docs, P2, P4, P7, P8, X2; S10 and S13 needed no change) implemented on top of v0.1.0; pyproject says 0.2.0 and CHANGELOG.md's v0.2.0 entry has both rounds. Not tagged, no release assets built: the lead tags, builds and releases.
**Last session:** 2026-12-26 (Session 5), the round-4 rulings. See the handoff entry below.
**Branch:** main (commits not pushed; the lead reviews and pushes).

**Next session:** "Discovered work" items 13, 16 and 17 (small; none blocks the release; 13 is the lead's, 17 stays as documented). CI (`.github/workflows/test.yml`) has never run on GitHub; check its first run after the push.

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

### 7. RESOLVED (`c2c61f3`, N2) A collection that contains itself cannot be re-encoded
Resolved: `SliceOf`, `ArrayOf` and `MapOf` (values) take a zero-argument callable, resolved once on first use, so a descriptor can refer to itself (`S: SliceOf = SliceOf(lambda: S)`). The decoder builds one descriptor per type ID, cached, with self-references for cyclic types, and the encoder reserves a collection's ID when its element leads back to it. Equality, hashing and repr are cycle-safe. Checked against Go both ways for `S []S`, `M map[string]M`, `A [2][]A` and a struct holding all three.

Go's `type S []S` (or a map of itself) decodes, but with no struct in the loop the decoded `SliceOf` refers to the recursion by the source stream's type ID, which means nothing to another stream, so encoding raises `GobEncodeError` (documented in docs/08). Fixing it needs a descriptor that can refer to itself, such as a named `SliceOf`.

### 8. RESOLVED (`787aed1`, P5; `74eb0ab`, N1) Decoded interface values lose their Go type name
Resolved by N1: `wrap_interfaces=True` on `Decoder` and `decode()` decodes every non-nil interface value to `GobInterface(name as sent, descriptor, value)`. Before that, resolved for structs only: a struct decoded from an interface keeps `go_name`, which the encoder sends back, so a decoded struct with interface fields holding structs re-encodes as it came. Still open for any other value (an `int`, a slice, a map), which decodes to the plain value; the round-2 spec keeps that.

The decoder returns the plain value, so a decoded struct whose interface field held an `int` (or an unregistered struct) cannot be re-encoded without wrapping the value in `GobInterface` again (documented). An opt-in decoder mode that returns `GobInterface` for interface values would make that round trip lossless; it changes what users see, so it needs a decision.

### 9. RESOLVED (`ac7345a`, P3) The zero-value budget can refuse very sparse wide data
Resolved: the rate is the `zero_value_budget` option of `Decoder` and `decode()` (default 64; `math.inf` turns the check off; `0` leaves the 1 Mi floor), and the error names it. The rule is unchanged and shared with gobts and gobdotnet, which refuse the same `make([]Wide300, 5157)` stream.

With 64 slots per byte, a struct value must average at least one byte per 64 declared fields once the first 1 Mi slots are spent. 100,000 values of a 300-field struct with one small field set (about 4 bytes each) exceed it. Each slot also costs about 45 bytes of memory in Python, so the worst case is about 3 KB per input byte: linear, as intended, but large. The constants are shared across ports (D1); revisit only together.

### 10. RESOLVED (`c457f4a`, Py6; `aa9c926`, N5) `Typing :: Typed` without `py.typed`
Resolved: `mypy --strict` passes over `pygob/` (configured in pyproject, run by `tests/test_typing.py` and so by CI), the wheel ships `py.typed`, and the classifier is back. `pygob.FieldType` names every field type descriptor.

`pyproject.toml` claimed `Typing :: Typed`, but the wheel ships no `py.typed` marker, so type checkers ignore pygob's annotations. mypy (not configured for the project) reports 9 errors in `encoder.py` and `types.py`, mostly field-descriptor parameters annotated `int | Schema` that take every descriptor; ruff is not configured either. Fix the annotations, then add the marker.

### 11. RESOLVED (`74eb0ab`, N1) Interface values that are not structs still need a wrapper to re-encode
Resolved: decode with `wrap_interfaces=True` and every interface value comes back as a `GobInterface` that re-encodes as it came, including a top-level `any` holding a struct, which Go refused before.

Item 8's remainder, kept apart because the spec settled structs only. The README and docs/02 say so. An opt-in `GobInterface`-returning decode mode is the likely fix; it needs a cross-port decision.

### 12. RESOLVED (`e6e80c8`, X2) A map key holding a non-nil pointer to a slice or map is refused, with a wrong reason
Resolved: inside a key, a slice decodes to a `tuple` and a map to the new `FrozenMap` (hashable, equal by items); the encoder takes both back, and Go reads the generator's `map[PK]int` back. Keys compare by value, so two Go keys whose pointees are equal are refused by S12. A map whose key type itself is a slice or map (which Go cannot declare) is still refused, with a correct message.

Go allows a slice or a map in a key struct through a pointer (`type PK struct{ N int; S *[]int }` is comparable), and gob flattens the pointer, so the key's field is a plain slice on the wire. pygob raises `GobDecodeError: map key holds a slice (type_id 65), which is not hashable; Go does not allow one either` (D4), and the last clause is wrong for pointers. A nil pointer decodes (to `None`, since `d5ddd30`). Repro: `go run` a program that encodes `s := []int{1}; map[PK]int{{N: 1, S: &s}: 1}` and pass the bytes to `pygob.decode`. Decoding it needs a hashable form for a slice or map inside a key (a tuple, a frozen mapping), which is a cross-port decision; at least the message should say "through a pointer".

### 13. RESOLVED (lead, 2026-12-26) CLAUDE.md's tables predate round 4
Resolved: the lead updated the decoded and encoding type tables and the interface-name order in CLAUDE.md.

CLAUDE.md's "Encoding types" table says `list` is a slice and `dict` a map; slices also take tuples and maps any mapping now, `[]byte` takes `bytearray` and `memoryview`, `bool` and `int` no longer cross, and ints are range-checked. Its "Interface values" paragraph says the encoder uses "the name `Encoder.register` gave the schema's name"; it is the name registered for the schema's definition (S1). Its "Decoded types" table lacks `FrozenMap` and the tuple for a slice in a key. Left alone: CLAUDE.md is the lead's to edit; the docs and README say all of this.

### 14. RESOLVED (`9c676d7`) A surrogate-escaped interface name is written but not read back
Resolved: the encoder writes interface names as strict UTF-8 and raises `GobEncodeError` ("interface type name ... is not valid UTF-8") for a lone surrogate or a surrogate-escaped byte, before writing anything, as it does for a name over 1,024 bytes. String values keep their surrogate escapes.


The encoder writes every string with `surrogateescape`, interface type names included, but the decoder reads names strictly (a name that is not UTF-8 is a `GobDecodeError`, per P5 in round 2). So `GobInterface("main.\udcff", ...)` encodes and pygob cannot decode it (Go reads any bytes). Either refuse such a name when encoding or read names with `string_errors`; a cross-port question, since gobts and gobdotnet read names strictly too.

### 15. RESOLVED (`d60a9f0`) `max_depth` is not validated
Resolved: `Decoder`, `decode()`, `Encoder` and `encode()` take an `int` of 1 or more, as `zero_value_budget` is checked: any other type (a `bool` included) is a `TypeError`, 0 or less a `ValueError`.

Neither `Decoder(max_depth=...)` nor the new `Encoder(max_depth=...)` checks its argument: a string or a float fails later with a `TypeError` from a comparison, a negative value refuses everything. gobts validates its option (RangeError). Validate both alike (an int, 0 or more) if wanted.

### 16. A stream cut between a value's messages is not sticky
S9 makes framing errors fatal: a corrupt length, a length at the limit, a stream ending inside a length or a body. A stream that ends cleanly between messages but inside a value (after a top-level interface's definition message, say) raises `GobDecodeError` once, and the next `decode()` then reports `EndOfStreamError`, as Go reports `io.EOF` after `io.ErrUnexpectedEOF`. The ruling's list does not cover this case, so it was left as it was; a loop that stops on `EndOfStreamError` still sees the error first.

### 17. Two registered names for one definition: the last wins
`Encoder.register` keys by the schema's definition (S1). Go's `a.Same{X int}` and `b.Same{X int}` share one, so `register("a.Same", A)` then `register("b.Same", B)` leaves `b.Same` for both, silently. A decoded struct keeps its own `go_name`, so round trips are unaffected; only hand-built values that rely on `register` are. Raising on a second, different name for one definition is an option.

### 18. RESOLVED (`5e66a73`) The encoder keeps every schema object it has seen
Resolved: the representatives (one per definition) are held, as their IDs need; every other schema object only through a `weakref.ref` keyed by `id()`, whose callback drops the entry when it is collected. A test collects 500 fresh schemas of three definitions and finds three entries left.

S1's identity cache maps each schema object to its definition's representative and holds it, so an `Encoder` that sees a new `Schema` object per value (a helper building one per call) grows by one small entry per value. Bounded for decoded values (one schema per type ID). A `WeakKeyDictionary` would not do as is: a `Schema` is unhashable by identity (it defines `__eq__`). Revisit only if a long-lived encoder shows it.

---

## Decisions log

- **2026-12-11 — `EndOfStreamError` subclasses `GobDecodeError`.** Existing read-until-exhausted loops (`except GobDecodeError`) keep terminating; new code catches `EndOfStreamError` to tell a finished stream from a truncated one. gobts's `EndOfStreamError` extends `GobError` instead; pygob keeps the subclass for backward compatibility.
- **2026-12-11 — Only a cut where a value ends is a clean end.** That includes the cut between a top-level interface's definition message and its continuation message, where encoding/gob's `Decode` returns a bare `io.EOF` (its nested `decodeTypeSequence` starts with `firstMessage = true`). pygob, like gobspect, reports that as truncation.
- **2026-12-11 — Nesting bound.** `Decoder(max_depth=10_000)` matches gobspect; Python's recursion limit binds first (about 400-500 levels at the default 1,000), and the `RecursionError` is converted to `GobDecodeError` in `decode()`. The decoder stays recursive; an iterative rewrite was not worth it.
- **2026-12-11 — Integers wider than 64 bits stay accepted.** They are a documented pygob extension (docs/08). The decoder still rejects them where they cannot mean anything: message lengths (over 8 bytes), floats (over 64 bits), type IDs (outside int32).
- **2026-12-11 — Struct end, element start.** As in encoding/gob, the end of a message ends a struct even without its 0 terminator. But no element of a slice, array or map may start at the end of a message (no encoder writes one there), which bounds elements by bytes even for empty structs.
- **2026-12-11 — Stricter than Go on wireTypes.** A wireType must define exactly one type; Go silently picks one of several. No encoder writes more than one.
- **2026-12-11 — The encoder sends definitions ahead, not inline.** Go writes a new concrete type's definition inside the value and splits the value across messages or chunks. pygob instead sends every definition the value needs as its own message before the value message (which it writes only once complete). Go's decoder accepts any number of definitions before a value, so the output is valid gob and an interface value's byte count is exact.
- **2026-12-11 (S2) — D4: only keys are frozen.** Map keys decode in hashable form at any depth; structs elsewhere, including a map's values, stay `GobStruct`. A key holding a slice or a map (which Go forbids) is a `GobDecodeError`. A frozen struct's array field that was not sent was `()`, the zero list turned into a tuple; since N4 (S4) it is `None`, as everywhere. `FrozenGobStruct` and `GobStruct` are siblings under `GobStructBase` and compare equal on type name and fields.
- **2026-12-11 (S2) — D3: strict by default.** `string_errors="replace"` can collapse distinct keys (documented with the other collapses); the encoder always encodes with `surrogateescape`, and a lone surrogate no byte escapes to is a `GobEncodeError`.
- **2026-12-11 (S2) — D1: the budget counts message bodies.** "64 × its byte length" is taken as the body length, without the length prefix, for every message, type definitions included; definitions inside an interface value are part of their message. pygob has no rollback after an incomplete value, so nothing restores the budget. A zero template is cached only once every field type is defined.
- **2026-12-11 (S2) — D2: names are the caller's.** `GobInterface` does not guess Go names from Python types (an `int` could be `int`, `int64` or `time.Duration`); a bare scalar in an interface is a `GobEncodeError` that shows the wrapper. A non-struct value inside an interface is written as a singleton (delta 0, then the value, zero or not), as Go's `encodeSingle` does. `encode_interface()` was removed outright: nothing was ever released.
- **2026-12-11 (S2) — D7: the time codec is exact.** It accepts exactly Go's version 1 (15 bytes) and version 2 (16 bytes) encodings; offset -60 minutes means UTC as in Go. A well-formed time Python cannot hold (offset of 24 h or more, year outside 1-9999, nanoseconds out of range) stays a `GobEncoded`, via `Unrepresentable`, which custom codecs may raise too.
- **2026-12-11 (S2) — D10: Go module under `tests/`.** Module `github.com/codepuke/pygob/tests`, `go 1.21` kept; commands run with `go -C tests`. Install docs use git URLs at the tag; the wheel and sdist are built for the release but nothing is published.
- **2026-12-11 (S3) — P3: the shared threshold stream.** `make([]Wide300, N)` of a 300-field struct, all zero, as the top-level value. Its three messages are the slice definition (13-byte body), the struct definition (2,612) and the value (N + 6), so N values are allowed iff 300N <= 1,048,576 + 64(2,631 + N), that is 236N <= 1,216,960: N = 5,156 decodes (1,546,800 <= 1,546,944) and 5,157 does not (1,547,100 > 1,547,008). The generator writes both from a child process of its own, so Wide300 gets IDs 64 and 65 as in a fresh Go program and no other fixture's IDs move; the files are byte-identical to gobts's and gobdotnet's.
- **2026-12-11 (S3) — P3: the option is a rate.** `zero_value_budget` is the per-byte rate; the 1 Mi floor is fixed. A `bool` or other non-number is a `TypeError`, a negative rate or NaN a `ValueError`; `math.inf` skips the accounting entirely.
- **2026-12-11 (S3) — P5: the bare name is the last resort.** The encoder names a struct in an interface by its `go_name`, then the `Encoder.register` name for its schema's name, then the schema's bare name; it used to raise for an unregistered struct. Only an empty name raises. `@gobstruct` no longer registers classes (its registry is gone), and `go_name` is not a constructor argument: it is set by the decoder, or assigned on a `GobStruct`.
- **2026-12-11 (S3) — P5: interface names are strict UTF-8.** A concrete type name that is not UTF-8 is a `GobDecodeError`, as a type definition's name is; `string_errors` applies to string values only.
- **2026-12-11 (S3) — P8: the kind parameter is `marshaler_type`.** The spec says "kind"; `Codec` already called it `marshaler_type`, so `register_codec` takes the same name, defaulting to `"gob"` and checked against the three kinds.
- **2026-12-11 (S3) — SemanticType decode stays manual.** The decoder has nothing to call `SemanticType.decode` on (the wire carries no named type), so the docs say to call it. The examples gained a member for Go's zero value: with `zero=Status.active`, encoding `Status.active` sent nothing and Go read `""`.
- **2026-12-11 (S3) — Docs blocks run.** `tests/test_docs.py` runs every ```python block of the README and docs/, each in a fresh module, in a directory holding the files the examples open.
- **2026-12-11 (S4) — N4: an absent array is `None`.** Go leaves out an array field only for a nil `*[N]T`, so it decodes to `None` (it was `[]`, which could not be re-encoded), in plain and frozen structs alike. In a key, an unsent slice or map field (a nil `*[]T` or `*map[K]V`, the only way a Go key holds one) is `None` as well: removing the old key loop had turned the slice case from `()` into an unhashable `[]`. Arrays must have exactly their type's length everywhere; a top-level array of the wrong length is refused before any definition is written. Breaking, so v0.2.0.
- **2026-12-11 (S4) — N2: lazy collection descriptors.** The element (or map value) of `SliceOf`/`ArrayOf`/`MapOf` may be a zero-argument callable, called once on first read of `elem_type`/`val_type` (properties, still assignable). A class is rejected with `TypeError` rather than called. Map keys stay eager: a key can lead back to its map only through a struct, whose `Schema` already breaks the cycle. Equality tracks the pairs under comparison, hashing unrolls four levels, repr prints a recursion as `...`. The decoder's per-type-ID descriptor cache replaces `_schemas`; a failed build rolls back every entry it added, and a type the stream never defined is a `GobDecodeError` (it used to leave the bare ID in the schema). The encoder identifies a cyclic collection by reference (kept alive in `_cyclic`) and gives it an ID on re-entry, as Go does.
- **2026-12-11 (S4) — N1: `wrap_interfaces`, off by default.** The wrapper holds the name as sent and the decoder's cached descriptor (a struct's is its `gob_schema`); the inner struct keeps `go_name`. A nil interface stays `None`. With the option on, an interface whose concrete type ID is 8 (the interface type itself; no Go encoder writes one) is a `GobDecodeError`; unwrapped it still decodes as before. The `interface_wrapped` fixture is written by a fresh child process of the generator (`fresh interface_wrapped`), so `time.Time` travels named and no other fixture's IDs move; it is `custom`, checked by `tests/test_wrap_interfaces.py`.
- **2026-12-11 (S4) — N3: closed without code.** Per-type zero templates exist since D1: `Decoder._struct_template` (decoder.py:694-718) builds and caches the shared zeros and the slice and map factories, `_zero_value_for` (:720) gives each field's zero, and `_decode_struct` (:569-575) copies the template with `dict(zeros)` and a fresh `[]`/`{}` per mutable field. Every shared zero is immutable (numbers, strings, `None`), absent structs and arrays are `None`, so templates never nest, and N4 adds nothing mutable. The one remaining cost, a slot per declared field per value, goes only with a shared-template overlay, which D1 rejected; no benchmark.
- **2026-12-11 (S4) — N10: CI.** `.github/workflows/test.yml`: push and pull_request to main, ubuntu-latest, Go 1.27.x, uv 0.13.13 with Python 3.10; gofmt and vet over `tests/`, a check that regenerating fixtures changes none, a go_verify warm-up, then `uv run --locked pytest` (which runs mypy). setup-uv is pinned by commit SHA, as gobts pins setup-bun. `.github` is kept out of the sdist.
- **2026-12-11 — Codec failures are decode errors.** An exception other than `GobError` from a registered codec surfaces as `GobDecodeError` with the original chained as `__cause__`. (Superseded by S3 in Session 5: every exception, `GobError`s included.)
- **2026-12-26 (Session 5) — S1: one type ID per definition.** Each struct schema object maps, through an identity cache (`Encoder._representatives`, holding the object), to the first schema met with the same definition: name, field names in order, and field types compared by wire identity (`types._same_wire_type`: primitives by ID, `SemanticType` by wire type, `Marshaler` by name and kind, collections by kind, length and children, co-inductively). Candidates are grouped by name and field names. Registries key by `id(representative)`; `register()` too, so a struct gets a registered name only if its schema is that definition. `Schema.__eq__` stays order-insensitive; the encoder never uses it. Two unnamed equal schemas now share an ID (N9's identity rule is gone). Collections keep their structural keys; a self-referential collection is still identified by its descriptor, so build it once.
- **2026-12-26 (Session 5) — S2: per-kind zeros.** A slice field is left out when `None` or an empty list or tuple; a map only when `None`; arrays and structs only when `None`. An absent map field still decodes to `{}` (judge).
- **2026-12-26 (Session 5) — S5: what a slot takes.** bool: `bool`; int/uint: `int` but not `bool`, within int64/uint64; float: `float` or `int`; complex: `complex`, `float` or `int`; string: `str`; bytes: `bytes`, `bytearray`, `memoryview`; slice/array: `list` or `tuple`; map: any `Mapping`; struct: `dict`, `GobStruct`, `FrozenGobStruct`, `@gobstruct` instance (a plain dataclass is refused), and a carried schema must share the slot's representative. Unknown dict or `GobStruct` keys are refused (judge). `_is_zero_value` says a value of the wrong kind is never zero, so `False` or `0.0` in an int field is refused, not omitted. The path in the message (`Outer.Items[1].Y`, `(key ...)`, `[...]` for a map value, `(go_name)` for an interface) is gathered innermost first as a list on the exception and written once by `encode()`, with the middle elided past 24 steps, so a 10,000-deep error costs linear time. The encoder refuses ints beyond 64 bits; the decoder still reads them (the 2026-12-11 decision stands for decoding).
- **2026-12-26 (Session 5) — S4: the encoder counts as the decoder.** `Encoder(max_depth=DEFAULT_MAX_DEPTH)` and `encode(max_depth=...)`; each struct, slice, array, map and interface value is a level, nil and empty included, scalars and marshalers none; an interface holding a struct is two. A test finds the decoder's least `max_depth` for six shapes and checks the encoder's is the same. `RecursionError` becomes `GobEncodeError` "value nests deeper than Python's recursion limit (N) allows", from None; at the default limit the encoder stops about 300 levels down (the decoder about 400-500).
- **2026-12-26 (Session 5) — S6: inference from any element.** At the top level only: if any element, key or value is `None` or a `GobInterface`, that position is `GOB_INTERFACE`; otherwise the first decides, as before. `encode(None)` writes `03 10 00 00`.
- **2026-12-26 (Session 5) — S7: checked at write time.** Covers `GobInterface` names, carried `go_name`s and registered names; not checked in `register()` or the `GobInterface` constructor.
- **2026-12-26 (Session 5) — S3: the nearest struct names the field.** A codec's exception becomes a private `_CodecFailure` (a `GobDecodeError`); the nearest enclosing struct converts it, once, to a plain `GobDecodeError` naming the struct and field, `decode()` converts one with no struct around it. `Unrepresentable` is still the signal to keep the `GobEncoded`. A map key whose hash raises is a `GobDecodeError` too.
- **2026-12-26 (Session 5) — S9: the framing errors.** A length prefix longer than 8 bytes, a length at or over pygob's 1 GiB message limit (the ruling said 64 MiB, gobspect's figure; pygob's limit did not change), and a stream ending inside a length or a body. Kept on `Decoder._broken`; `decode()` checks it first. Empty messages still raise as before (out of scope).
- **2026-12-26 (Session 5) — S11: what is counted.** Only maps of more than 64 entries; only keys that grew the dict (duplicates fall to S12); not str, bytes, or ints within the hash modulus (2**61 - 1), whose hashes a stream cannot aim. Measured cost on 100,000-entry maps: int 131 -> 146 ms, str 144 -> 155, float 149 -> 203, [2]int 335 -> 387, struct 595 -> 660, UUID with codecs 346 -> 389; 8-entry maps unchanged.
- **2026-12-26 (Session 5) — S12: fewer entries than the count is an error.** Checked after the map is built, for every map, including a `FrozenMap` in a key; the message names all three remedies.
- **2026-12-26 (Session 5) — X2: a key's slices and maps.** Tuple and `FrozenMap` only inside a key (`_in_key`); `FrozenMap` is exported. A map whose key type is itself a slice or a map stays refused, with "which Go does not allow".
- **2026-12-26 (Session 5) — P7: protocols, not BinaryIO.** `pygob.types.SupportsRead` (`read(n, /) -> bytes`) and `SupportsWrite` (`write(b, /) -> object`), not in `__all__`. `schema_of` takes an `@gobstruct` class or instance only. The hunter's user2.py is kept as the new docs example (with `schema_of`), imports sorted: as written it used `__gob_schema__`, which no annotation can make visible.
- **2026-12-26 (Session 5) — Follow-ups 14, 15, 18.** Interface names are encoded strictly (no surrogate escapes), the length check after. `max_depth` follows `zero_value_budget`'s style: `TypeError` for the type, `ValueError` for the value, and 1 is the least (0 refused every value anyway). The S1 cache holds non-representative schemas weakly; a `Schema` is unhashable, so the key is `id()` and the reference is checked on lookup. Item 17 stays as documented; item 13 (CLAUDE.md) is the lead's.
- **2026-12-26 (Session 5) — P8: literal blocks, run.** `tests/test_docstrings.py` runs every literal block (after a line ending in a colon) of every docstring in the package, a docstring's blocks in order in one namespace, after pygob's names, `io`, `enum` and `dataclass` are imported, beside a `data.gob`. Not `doctest`: the docstrings use `::` blocks, as the docs do, and none prints. `register_codec` refuses a class only if it holds the function as a static or class method (as `TimeCodec` does), so `bytes` still works as an encode function.
- **2026-12-27 — Dependencies.** `uv lock --upgrade`: mypy 2.5.0, pytest 9.2.0 and their dependencies. CI moves to uv 0.14.0 and runs on Python 3.10 and 3.15 (1353 passed on 3.10, 3.14 and 3.15 under uv 0.14, which reads the lock unchanged); the classifiers list 3.14 and 3.15. `requires-python` stays `>=3.10`, though 3.10 reached end of life in October 2026.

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

---

### 2026-12-11 (Session 3)

**Summary:** Implemented the round-2 review spec. P3: `zero_value_budget` on `Decoder` and `decode()`, an error that names it, and the threshold stream shared with gobts and gobdotnet (N = 5,156 decodes, 5,157 does not). P4: one limits table in docs/03, Go's 8 GiB message cap, the 1,024-byte interface-name limit. P8: codecs apply only to their kind; `register_codec(..., marshaler_type="gob")`. `Decoder.register` is removed. P5: structs from interfaces keep `go_name`, which the encoder sends back ahead of its registry and the bare name. Docs: unnamed marshaler values (P1), the overview and the README's opening claim (P2), file links (P6), no em-dashes (P7), -60 to -119 seconds (Py1), SemanticType (Py2), stale claims (Py3, Py5), runnable blocks with a test (Py4), and the README's exception table, layout, related projects. Py6: PRD.md deleted, sdist excludes internal files, `Typing :: Typed` dropped.

**Done:**
- `c457f4a` Drop the stray PRD.md, keep internal files out of the sdist (Py6)
- `ac7345a` Add the zero_value_budget option; share the threshold stream (P3, P4)
- `b628c67` Apply a codec only to values of its kind (P8)
- `298c79d` Remove Decoder.register, which nothing read
- `787aed1` Keep a struct's registered Go name from an interface (P5)
- `9fb72ee` Document marshaler values that arrive without a type name (P1, Py1, Py2)
- `1672573` Docs: overview, file links, no em-dashes, runnable examples (P2, P6, P7, Py3, Py4, Py5)
- `04125d6` Fix TimeCodec's offset docstring and CLAUDE.md's stale lines (Py1, Py3)
- `b45bae5` CHANGELOG: the round-2 behaviour in v0.1.0
- `70446c3` Clear the lint findings the round-2 tests added
- this file

New fixtures (generated; existing fixtures unchanged): `zero_value_budget_fits`, `zero_value_budget_exceeds`, `interface_go_names`, `marshaler_unnamed`. New `go_verify` case `any_slice_stream` and type `PtrPoint` (`gob.Register(&PtrPoint{})`). New test file `test_docs.py`. Suite: 1015 passed (`uv run pytest`), about 6 s; mypy and ruff report what they did after Session 2.

**Left:** "Discovered work" items 7, 10 (annotations and `py.typed`) and 11. Tag, push and release are the lead's.

---

### 2026-12-11 (Session 4)

**Summary:** Implemented the round-3 rulings assigned to pygob, in the order N5, N4, N2, N1, N10, N8, and closed N3. N5: `mypy --strict` passes (configured in pyproject, run by a test), `py.typed` ships, `Typing :: Typed` is back, `FieldType` is exported. N4: an absent array field decodes to `None`, and arrays of the wrong length are refused everywhere. N2: collection descriptors can refer to themselves through a callable, the decoder builds them for cyclic types, and the encoder writes them, so Go's `S []S`, `M map[string]M` and `A [2][]A` round-trip. N1: `wrap_interfaces=True` keeps every interface value's Go name. N10: a GitHub Actions workflow. N8: version 0.2.0, install snippets at v0.2.0, a v0.2.0 CHANGELOG section with the breaking changes. N3: no code, closed in the decisions log.

**Done:**
- `aa9c926` Type-check pygob with mypy --strict and ship py.typed (N5)
- `994aa98` Decode an absent array field to None; check array lengths everywhere (N4)
- `c2c61f3` Encode collections that contain themselves (N2)
- `74eb0ab` Add wrap_interfaces: keep every interface value's Go name (N1)
- `2b52b6f` Add CI: Go checks, fixture freshness and the test suite (N10)
- `95875e2` Prepare v0.2.0: version, install snippets, CHANGELOG (N8)
- `fc2e299` PROGRESS.md: round-3 items, decisions and handoff
- `d5ddd30` Keep an unsent slice or map field of a map key None (N4 follow-up)
- this file

New fixtures (generated, deterministic; existing fixtures unchanged): `array_absent`, `recursive_collections`, `interface_wrapped` (from a fresh child process), `map_any_distinct_keys`, `map_pointer_field_key`. The generator's Go alias `M` is now `J`, freeing `M` for `type M map[string]M`. New `go_verify` cases `array_absent_stream`, `recursive_collections_stream` and `map_pointer_field_key`, and registrations for `Celsius`, `time.Time`, `map[string]interface{}`, `S`, `M`, `A`. New test files: `test_typing.py`, `test_arrays.py`, `test_recursive_collections.py`, `test_wrap_interfaces.py`. Suite: 1103 passed (`uv run --locked pytest`, about 20 s; 1099 also passed on Python 3.14 before the follow-up); `uv run mypy` clean; ruff 99 findings, down from 103, none new.

**Left:** Nothing from the rulings; "Discovered work" item 12. Tag, push, release assets and the first CI run are the lead's.

---

### 2026-12-26 (Session 5)

**Summary:** Implemented the round-4 rulings for pygob (judge_ports4.md), in the order P2, S1, S2, S5, S6, S7, S4, S3, S8, S9, S11, S12, P4, X2, P7, P8, then the T13 docs. P2: encoding appends to one buffer, linear (8 MB in 0.05 s, was 7.7 s), bytes unchanged. S1: struct schemas share a type ID exactly when their definitions are identical, so same-named Go types from two packages round-trip, and one Go type never reaches a field through two IDs. S2: empty slices are left out, empty maps sent. S5: every value is checked against its slot's Go kind, with the path in the error. S6: `None` makes an interface position; `encode(None)` writes a top-level nil interface. S7: interface names over 1,024 bytes are refused. S4: the encoder enforces the decoder's depth limit, counted the same, and `RecursionError` is a `GobEncodeError`. S3: every codec exception is a `GobDecodeError`. S8: an interface of an interface is always an error. S9: framing errors are fatal and sticky. S11: maps that flood one hash are refused. S12: maps whose Go keys collapse in Python are refused. P4: exact durations, truncation toward zero, range check. X2: a key's pointer fields decode to `tuple` and `FrozenMap`. P7: stream protocols, bytes-like `decode()`, `schema_of`, four user programs type-checked. P8: docstring examples fixed and run; codec classes refused with a `TypeError` naming `Codec`. T13: absent marshaler fields documented. S10 and S13 needed nothing.

**Done:**
- `d2db220` Encode into one growing buffer: linear time (P2)
- `b381502` Give struct schemas one type ID per definition, not per name (S1)
- `e68ec59` Leave out empty slice fields; keep sending empty maps (S2)
- `26a2aeb` Check every encoded value against its slot's Go kind (S5)
- `5eb0d2b` Infer interfaces from None; encode a top-level nil interface (S6)
- `2256a62` Refuse interface type names longer than Go reads (S7)
- `b1bad87` Enforce the decoder's depth limit when encoding (S4)
- `d18b251` Wrap every codec exception in GobDecodeError (S3)
- `5f83593` Refuse an interface whose concrete type is an interface, always (S8)
- `d322ea8` Make framing errors fatal and sticky (S9)
- `c681f4b` Refuse maps whose keys flood one Python hash (S11)
- `7327dfa` Refuse a map whose distinct Go keys collapse in Python (S12, P5)
- `c23e931` Convert durations exactly, truncating toward zero (P4, S14)
- `e6e80c8` Decode a key's slice or map pointer field hashable (X2)
- `f831963` Type the streams as protocols; add schema_of (P7)
- `841d03c` Fix and run the docstring examples; refuse codec classes (P8)
- `0d9db60` Document absent marshaler fields: None, either way (T13)
- `d04e891` CHANGELOG: the round-4 fixes in v0.2.0
- `488d304` README: the new modules, test files and Go packages in the layout
- `d2d154e` Check S5's new value forms against Go
- `96fde4f` PROGRESS.md: round-4 items, decisions and handoff
- `9c676d7` Refuse an interface name that is not valid UTF-8 (PROGRESS 14)
- `d60a9f0` Validate max_depth on Decoder and Encoder (PROGRESS 15)
- `5e66a73` Hold schema objects weakly in the S1 cache (PROGRESS 18)
- this file

New fixtures (generated, deterministic; existing fixtures unchanged): `samename`, `samepair`, `samename_iface`, `samename_stream`, `sameshape` (from the new Go packages `tests/samename/a` and `b`), `struct_empty_collections`, `top_any_slice_nil_first`, `top_any_map_nil_value`, `top_nil_interface`, `map_pointer_field_key_set`, `map_pointer_field_key_equal`, `map_time_struct_keys` (from a fresh child process, `timekeys`, so the time travels named). New `go_verify` cases: the five same-name ones, `point_map`, `two_nodes`, `struct_empty_collections`, `map_string_any_stream`, `map_pointer_field_key_set`, `map_time_struct_keys`. New test files: `test_same_name.py`, `test_omitted_fields.py`, `test_value_checks.py`, `test_encode_depth.py`, `test_docstrings.py`, and `tests/typecheck/` (type-checked by the mypy job, never run). Suite: 1353 passed after the follow-ups (`uv run --locked pytest`, about 10 s, mypy included), also on Python 3.14; gofmt, vet and the fixture check clean; ruff 98 findings, down from 99, none new. The hunter's 44 Go round-trip cases (`hunt-pygob/rtbin`) now fail only as documented: same_name and top_any_slice_nil_first pass, and two unwrapped interface-key cases became the S12 error.

**Left:** "Discovered work" items 13 (the lead's), 16 and 17 (documented). Tag, push, release assets and the first CI run are the lead's.
