# Changelog

## v0.2.0

Interface values can keep their Go names, collections that contain
themselves encode, an absent array field round-trips, and pygob is typed.
The encoder checks every value against its Go kind, keeps same-named
struct types apart, and enforces the decoder's limits; the decoder refuses
what would lose data silently.
Install it from GitHub: `pip install git+https://github.com/codepuke/pygob@v0.2.0`,
`uv add git+https://github.com/codepuke/pygob --tag v0.2.0`, or the wheel
attached to the GitHub release.

### New

- `wrap_interfaces=True`, on `Decoder` and `decode()`, decodes every interface
  value that is not nil to a `GobInterface`: the name its Go type was
  registered under, as the stream sent it, the descriptor of its concrete
  type, and the value decoded as usual. That holds in fields, elements, map
  keys and values, at any depth, and for a top-level interface value. So any
  value re-encodes into an interface as it came, under the same name: an
  `int`, a `main.Celsius` (a named `float64`), a `time.Time`, a slice or a map,
  as well as a struct, whose `go_name` is kept too. A top-level `any` holding a
  struct, which re-encoded as a plain struct that Go refuses to decode into an
  `any`, now round-trips. Wrapped interface map keys that differ in Go stay
  distinct (`int(1)`, `int64(1)`, `true` and `1.0` are four keys). A nil
  interface is still `None`. The option is off by default.
- A collection can contain itself with no struct in between, as Go's
  `type S []S`, `type M map[string]M` and `type A [2][]A` do: `SliceOf` and
  `ArrayOf` take their element, and `MapOf` its values, as a callable of no
  arguments, called once when first needed: `S: SliceOf = SliceOf(lambda: S)`.
  The decoder builds such descriptors for a stream's cyclic types, so a decoded
  struct holding one re-encodes; the encoder gives the collection its type ID
  when its element leads back to it, as Go does. Two descriptors that describe
  the same type compare and hash equal however they were built, and print the
  recursion as `...`.
- pygob is typed: the wheel ships `py.typed`, the annotations pass
  `mypy --strict`, and `pygob.FieldType` is the type of any field type
  descriptor (a `GOB_*` constant, `Schema`, `SliceOf`, `MapOf`, `ArrayOf`,
  `Marshaler` or `SemanticType`). `Typing :: Typed` is back among the
  classifiers. The test suite runs mypy, and CI runs the suite on every push
  and pull request. `Decoder` and `Encoder` take any object with `read(n)` or
  `write(b)` (the `SupportsRead` and `SupportsWrite` protocols in
  `pygob.types`), so a gzip file, a pipe or a zip member type-checks, and
  `decode()` takes `bytes`, `bytearray` or `memoryview`. `pygob.schema_of(cls)`
  returns an `@gobstruct` class's schema, typed; the docs use it where they
  used `Point.__gob_schema__`. The suite type-checks four user programs
  written from the docs.
- `Encoder(max_depth=...)` and `encode(max_depth=...)`, 10,000 by default, the
  decoder's limit, counted as the decoder counts (each struct, slice, array,
  map and interface value is a level), so a value that encodes at a depth
  decodes with the same `max_depth`. Running out of Python's stack while
  encoding is a `GobEncodeError`, never a `RecursionError`.
- `encode(None)` writes a top-level nil interface, `03 10 00 00`, as Go's
  `Encode(&x)` does for a nil `any`. A top-level list's elements, or a dict's
  keys or values, are interfaces when any of them is `None` or a
  `GobInterface`, so Go's `[]any{nil, 1}` or `map[string]any{"a": nil}`
  decoded with `wrap_interfaces` re-encodes with no types given.
- `FrozenMap`, an immutable, hashable mapping: a map a key struct holds
  through a pointer field (`*map[K]V`) decodes to one, and a slice
  (`*[]T`) to a `tuple`, where both used to be a `GobDecodeError`. The encoder
  takes both back.

### Breaking changes

- Every encoded value is checked against the Go kind of its slot, and a
  mismatch is a `GobEncodeError` naming where the value is (`Outer.Items[1].Y`,
  a map key, an interface's concrete type), the Go kind and the Python type.
  Values that used to be written differently, or dropped, are refused: a
  `bool` in an `int`, `uint`, `float` or `complex` slot, or an `int` in a
  `bool` slot (`[True, 2]` came back `[True, True]`); an `int` outside int64,
  or outside uint64 for a `uint` slot, which Go refuses (the decoder still
  reads wider integers from other writers); a dict or `GobStruct` key that is
  not a field of its schema, which was dropped; a plain dataclass, not an
  `@gobstruct` one, as a struct; a `GobStruct` or `@gobstruct` instance whose
  schema is of another type than its field's; a float too large for a
  float64, which raised `OverflowError`. Exceptions from your own code while
  encoding (a `SemanticType` converter, a codec) are `GobEncodeError` with the
  original as `__cause__`. In return, slices take tuples, maps any mapping,
  `[]byte` a `bytearray` or `memoryview`, at the top level too.
- Two struct schemas get one type ID exactly when they produce the same
  definition: the same name, the same field names in the same order, and the
  same field types. Same-named types of different shapes, such as Go's
  `a.Point` and `b.Point`, used to share the first one's ID, so values landed
  in the wrong fields or Go refused the stream. Two equal unnamed schemas now
  share an ID, where each had its own. `Encoder.register` names a definition,
  not a bare name, so a struct takes a registered name only if its own
  schema is that type.
- An empty list or tuple in a slice field is left out, as Go leaves out an
  empty slice; it was sent with a count of 0. An empty map is still sent, as
  Go sends one, and an absent map field still decodes to `{}`.
- A map whose keys are distinct in Go but would be equal in Python is a
  `GobDecodeError` naming the remedies, where the last entry used to win:
  `int(1)`, `int64(1)`, `true` and `1.0` in a `map[any]T` (decode with
  `wrap_interfaces=True`), `time.Time` keys at one instant in two zones or
  under a microsecond apart with `DEFAULT_CODECS` (decode without codecs),
  strings made equal by `string_errors="replace"`, two key structs whose
  pointer fields point at equal values, and a key a forged stream repeats.
- A map with more than 64 distinct keys sharing one Python hash is a
  `GobDecodeError` naming hash flooding (see below).
- A framing error, a message length longer than 8 bytes or at the size
  limit, or a stream that ends inside a length or a message, is fatal: every
  later `decode()` raises `GobDecodeError` ("gob stream unusable after an
  earlier framing error: ...", with it as `__cause__`), never
  `EndOfStreamError`. pygob used to read on from the wrong place, as Go does.
- Every exception a codec raises is a `GobDecodeError` naming the type and
  the field, with the original as `__cause__`. pygob's own errors were let
  through, so a codec that decoded a nested gob payload and met its end
  ended the caller's read loop as if the stream had.
- An interface whose concrete type is the interface type itself is a
  `GobDecodeError` with or without `wrap_interfaces`, as in Go; unwrapped,
  it decoded to `None`.
- `timedelta_to_duration`, which `GOB_DURATION` uses, is exact (it went
  through a float, so 1 s + 1 µs reached Go as 1.000000999 s) and raises
  `GobEncodeError` beyond `time.Duration`'s ±292 years.
  `duration_to_timedelta` truncates toward zero, as Go's `Duration.Truncate`
  does: -1,500 ns is -1 µs, where it was -2 µs.
- `max_depth`, on `Decoder`, `decode()`, `Encoder` and `encode()`, must be an
  `int` of 1 or more: any other type (a `bool` included) is a `TypeError`,
  and 0 or less a `ValueError`, as `zero_value_budget` checks its value. The
  decoder used to take anything and fail later, or refuse every value.
- `Decoder` and `Encoder` raise `TypeError` naming `Codec` for a `codecs`
  value that is not a `Codec`, such as the `TimeCodec` class an old docstring
  showed (it raised `AttributeError`), and `register_codec` for a class like
  `TimeCodec` or a `Codec` where a function goes.
- An absent array field decodes to `None`, as an absent struct field does; it
  was `[]` (`()` in a frozen map key). Go leaves an array field out only when
  it is a nil pointer (`*[3]int`), so `None` re-encodes as that nil pointer,
  where `[]` failed to encode at all. In a map key, a slice or map field that
  was not sent (Go's nil `*[]T` or `*map[K]V`, the only way a key holds one) is
  `None` too: it was `()` for a slice, and a map made the key unhashable.
- Every array must have exactly its type's length wherever it appears: a
  field, an element, a map key or value, the top level, an interface value.
  `GobEncodeError` names both counts, and a top-level array of the wrong
  length is refused before any type definition is written.
- `SliceOf.elem_type`, `ArrayOf.elem_type` and `MapOf.val_type` are properties
  that resolve a callable on first read. They can still be assigned. A class
  given as an element raises `TypeError`, since calling one makes no
  descriptor.
- Decoded schemas never refer to a type by the source stream's type ID: a
  collection that contains itself is described by a `SliceOf`, `ArrayOf` or
  `MapOf` that refers to itself. A value whose type refers to a type the
  stream never defined is a `GobDecodeError`, as in Go; it used to decode, with
  the undefined type's ID in its schema.

### Fixed

- Encoding is linear in the size of the value: every struct and collection
  body was rebuilt with `bytes +=`, so an 8 MB slice of 2 KiB strings took
  7.7 s (now 0.05 s). The bytes written are unchanged.
- The encoder refuses an interface type name over 1,024 bytes of UTF-8,
  which Go's decoder and pygob's refuse, rather than write it, and one that
  is not valid UTF-8 (a lone surrogate, or a surrogate-escaped byte), which
  pygob's decoder refuses.
- Two docstring examples did not work: `SemanticType`'s used the member Go
  sends as its zero (`zero=Status.active`), so `Status.active` reached Go as
  `""`; the codecs module's passed classes as codecs. Every docstring example
  now runs in the test suite.

### Hardening against untrusted input

- Python does not randomize the hashes of ints, floats, complex numbers,
  tuples of them or UUIDs, so a valid stream could choose map keys that all
  share one, making the decode quadratic (40,000 `complex128` keys took
  9.8 s; Go, 5 ms). A map of more than 64 entries now has its distinct keys
  counted per hash, except strings, bytes and ints below 2**61 - 1, whose
  hashes a stream cannot aim, and more than 64 sharing one is a
  `GobDecodeError`. Counting costs about a tenth more time on such maps, and
  nothing on smaller ones.

### Notable behaviour

- The decoder builds one descriptor per type ID and caches it, so a struct's
  schema, the descriptors inside it and a wrapped interface value's type are
  shared objects.
- A nil Go map and an empty one both decode to `{}`, and `{}` re-encodes as an
  empty map, so Go reads a non-nil map back; `None` sends a nil map. An absent
  marshaler field (Go omits a zero value and a nil pointer alike) decodes to
  `None`, codecs or not, and `None` re-encodes as absent; a zero `datetime`
  set by hand is sent where Go would omit it.
- A collection that contains itself is identified by its descriptor object,
  so build one descriptor per such Go type and reuse it.
- An `Encoder` keeps one struct schema per definition, the first it meets,
  and holds every other schema object only through a weak reference, so a
  helper that builds a new `Schema` per value costs it nothing per value.
- The fixtures and Go checks gained the shapes above: Go writes each, pygob
  decodes and re-encodes it, and Go reads back an equal value. They include
  same-named struct types from two Go packages (`tests/samename`), empty and
  nil collections, nil interfaces first in a collection and at the top level,
  time keys that collapse as datetimes, and key structs with pointer fields.

## v0.1.0

First release. pygob is a pure-Python encoder and decoder for Go's
`encoding/gob` format, with no dependencies beyond the standard library. It
reads the streams Go writes and writes streams Go reads, and its tests check
both directions against Go itself: fixtures generated by `encoding/gob`, and a
Go program that decodes what pygob encodes.

pygob needs Python 3.10 or later, and is not published on PyPI. Install it
from GitHub: `pip install git+https://github.com/codepuke/pygob@v0.1.0`,
`uv add git+https://github.com/codepuke/pygob --tag v0.1.0`, or the wheel
attached to the GitHub release.

### What it does

- `Decoder` and `Encoder` read and write a stream of values; `decode()` and
  `encode()` handle one value in a `bytes`, and `decode()` takes the same
  `codecs`, `string_errors`, `max_depth` and `zero_value_budget` options as
  `Decoder`.
- Scalars decode to `int`, `float`, `bool`, `str`, `bytes` and `complex`;
  slices and arrays to `list`; maps to `dict`; structs to `GobStruct`, a
  dict-like value with attribute access that carries its Go type name and
  schema; interface values to the value they hold, and a nil interface to
  `None`. Named primitive types such as `type Status string` decode to the
  primitive; `SemanticType.decode` converts one when called.
- Structs encode from a `Schema` plus a `dict`, from a `@gobstruct` dataclass,
  or from a decoded `GobStruct`. `UInt` marks an unsigned integer, a `tuple`
  is an array, `SemanticType` maps named Go types such as `time.Duration` to
  Python types, and `SliceOf`, `MapOf`, `ArrayOf` and `Marshaler` describe
  fields.
- Types that implement `GobEncoder`, `BinaryMarshaler` or `TextMarshaler`
  decode to `GobEncoded(type_name, data, kind)`, or, with `DEFAULT_CODECS`,
  `time.Time` to `datetime` and `uuid.UUID` to `uuid.UUID`. Custom codecs
  plug in by type name and kind: `Codec(..., marshaler_type=...)` or
  `Decoder.register_codec(type_name, decode_fn, marshaler_type="gob")`.

### Notable behaviour

- Decoded structs re-encode as they came. A `GobStruct`'s schema describes
  marshaler fields as `Marshaler(name, kind)` and array fields as
  `ArrayOf(elem, length)`, and a `GobEncoded` is written back verbatim, with
  its kind, without consulting any codec.
- A struct decoded from an interface keeps the name Go registered its type
  under, as `go_name` (`"main.Point"`, or `"*main.Point"` for
  `gob.Register(&Point{})`), and re-encoding it into an interface sends that
  name. `go_name` is not part of equality, hashing or the repr. Any other
  value decoded from an interface is the plain value, and needs a
  `GobInterface` to go back into one.
- A codec applies only to values of its kind: a codec for a
  `BinaryMarshaler` such as `uuid.UUID` needs `marshaler_type="binary"`, and
  one left at the default kind, `"gob"`, decodes none of a binary type's
  values, which stay `GobEncoded`.
- Go sends no type name for a marshaler reached through a pointer, a map key
  or value, or an array element, and then omits it process-wide. Such a value
  decodes to a `GobEncoded` named `""`, which no codec claims; a codec's
  `decode` reads its bytes when called by hand.
- Recursive types encode: linked lists, trees and mutually recursive structs.
  As in Go, a struct's type ID is assigned before its fields' types are sent.
- Map keys decode in hashable form: a struct key as a `FrozenGobStruct`
  (immutable, equal to a `GobStruct` with the same type and fields), an array
  key as a `tuple`, a marshaler key as a `GobEncoded`. Go sends a struct type
  first reached as a map key or element with an empty name, so look keys up
  by the decoded key's `gob_type`.
- `GobInterface(go_name, wire_type, value)` puts any value in an interface,
  under the name Go knows its type by (`int`, `[]string`, `map[string]int`,
  `main.Point`). At the top level it writes a top-level interface value, as
  Go's `Encode(&x)` with `x` of type `any` does. Structs need no wrapper: the
  encoder names one by its `go_name`, then by the name `Encoder.register`
  gave its schema's name, then by the schema's bare name. `@gobstruct` does
  not register a class; register `Class.__gob_schema__` under the Go name.
- Strings must be valid UTF-8 by default. `string_errors="surrogateescape"`
  keeps any bytes, and the encoder writes them back unchanged;
  `string_errors="replace"` uses U+FFFD.
- The time codec accepts exactly what Go's `time.Time.UnmarshalBinary`
  accepts (version 1 at 15 bytes, version 2 at 16). A time Python cannot
  hold, such as a year outside 1 to 9999 or a zone offset of 24 hours or
  more, stays a `GobEncoded`; a custom codec raises `Unrepresentable` to do
  the same.
- Go map keys that are distinct in Go but equal in Python (`true`, `1` and
  `1.0`; `int(1)` and `uint(1)`) share one `dict` key, and the last one
  decoded wins. This is documented rather than raised.
- A stream that ends cleanly between values raises `EndOfStreamError`, a
  subclass of `GobDecodeError`; a stream cut anywhere else raises
  `GobDecodeError`.

### Hardening against untrusted input

- Every count and length in a stream is checked against the bytes present,
  so a forged count allocates nothing; message bodies are read in chunks, and
  messages of 1 GiB or more are refused.
- Type IDs outside Go's `int32` range, reserved or repeated type definitions,
  malformed type definitions and out-of-range struct fields are rejected.
- Nesting stops at `max_depth` (10,000 by default) or Python's recursion
  limit, whichever comes first, with `GobDecodeError`, never `RecursionError`.
- The zero-value budget bounds what a small stream can make the decoder
  build: each `Decoder` starts with 1 Mi (1,048,576), earns 64 per
  message-body byte read, and every struct value spends its declared field
  count. A stream that overdraws it raises `GobDecodeError` naming the
  option, `zero_value_budget`, which sets the rate per byte: `math.inf` turns
  the check off, `0` leaves the floor alone, and a negative rate or NaN raises
  `ValueError`. pygob, gobts and gobdotnet draw the line at the same element:
  `make([]Wide300, 5156)` of a 300-field struct decodes, and 5,157 does not.
- An interface value's type name is limited to 1,024 bytes and must be valid
  UTF-8.
- An exception from a codec surfaces as `GobDecodeError`, with the original
  as its cause.

### Decisions

- The encoder sends each type definition as a message of its own, ahead of
  the value that needs it, rather than inside the value as Go does. Go's
  decoder accepts this, and an interface value's byte count stays exact.
- The encoder's first type ID is 65; Go's is 64. Any ID from 64 up is valid.
- Python integers wider than 64 bits encode and round-trip within pygob, as
  an extension Go's decoder does not accept. Message lengths, floats and type
  IDs that wide are rejected.
- The Go programs that generate fixtures and verify pygob's output are a
  module of their own under `tests/`, so a release tag is not a Go module
  version.
- `Decoder` has no `register` method: the decoder never needed a schema, so
  nothing read one. Every Python block in the README and docs runs on its
  own, and a test runs them all.
