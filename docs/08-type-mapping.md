---
title: Type Mapping & Limitations
---

# Type Mapping & Limitations

## Type mapping

| Go type | Python type (decoded) | Python type (encoded) |
|---|---|---|
| `int` | `int` | `int`, within int64 (see [What each field takes](02-encoding.md#what-each-field-takes)) |
| `uint` | `int` | `UInt(n)`, or an `int` in a `GOB_UINT` field, within uint64 |
| `bool` | `bool` | `bool` |
| `float64` | `float` | `float` |
| `complex128` | `complex` | `complex` |
| `string` | `str` (see `string_errors` for bytes that are not UTF-8) | `str` |
| `[]byte` | `bytes` | `bytes`, `bytearray` or `memoryview` |
| `[]T` | `list` (`tuple` in a map key, which holds one through a pointer field) | `list` or `tuple` (with `elem_type` or schema) |
| `[N]T` | `list` of N elements (`tuple` as a map key); an absent field (Go omits only a nil `*[N]T`) decodes to `None`, like an absent struct field | `list` (with `array_length`), or `tuple`, of exactly N elements |
| `map[K]V` | `dict` (`FrozenMap` in a map key); a nil map and an empty one both decode to `{}` (see below) | `dict` (with `key_type`/`elem_type` or schema); `None` in a field is a nil map |
| `struct` | `GobStruct` (`FrozenGobStruct` as a map key) | `dict` + `Schema`, `GobStruct`, `FrozenGobStruct`, or `@gobstruct` dataclass |
| `interface{}` | inner value (a struct keeps its `go_name`), or with `wrap_interfaces=True` a `GobInterface(go_name, wire_type, value)` | `GobInterface(go_name, wire_type, value)`, or a struct; see [Interface Values](06-interfaces.md) |
| `GobEncoder` / `BinaryMarshaler` / `TextMarshaler` | `GobEncoded(name, bytes, kind)`, or a custom type with a codec; an absent field is `None` (see below) | `GobEncoded`, or a codec's type in a `Marshaler(name, kind)` field or via `encode_gob_encoded()` |
| `time.Time` (with `DEFAULT_CODECS`) | `datetime.datetime`, or `GobEncoded` beyond its range | `datetime` in a `Marshaler("Time", "gob")` field, or `encode_gob_encoded(dt, "Time")` |
| `uuid.UUID` (with `DEFAULT_CODECS`) | `uuid.UUID` | `uuid.UUID` in a `Marshaler("UUID", "binary")` field, or `encode_gob_encoded(u, "UUID")` |
| `time.Duration` | `int` (nanoseconds) | `timedelta` with `GOB_DURATION` in the schema |
| named primitive (e.g. `type Status string`) | underlying primitive | custom Python type via `SemanticType` |

Go leaves a marshaler field out both when it holds the type's zero value (a
zero `time.Time`, since `IsZero()` says so) and when it is a nil pointer (a nil
`*time.Time`), and the wire cannot tell the two apart. So an absent marshaler
field decodes to `None`, codecs or not: decoding Go's zero time would misreport
every nil pointer. `None` encodes as an absent field again, which Go reads back
as it was. A zero `datetime` (year 1, January 1) that you set yourself is sent,
where Go would leave it out; Go reads it as the zero time either way, so that
is harmless.

A nil Go map (or a nil `*map[K]V`) and an empty one both decode to an empty
`dict`, and an empty `dict` re-encodes as an empty map, so Go reads a non-nil
map back. Set the field to `None` to send Go a nil map. This loses only in the
safe direction: a Go program can write to the map it gets back, which it could
not do to a nil one. A slice is different only in that gob itself cannot tell
a nil one from an empty one: Go leaves both out, and pygob leaves out `[]` and
`()` the same way.

## Limitations

- **`interface{}` encoding needs the Go type's name.** Decoding does not, since
  the stream is self-describing. Encoding a value into an interface needs the
  name Go knows its type by: wrap it in `GobInterface(go_name, wire_type,
  value)`, or, for a struct, let it carry a `go_name`, or call
  `encoder.register(go_name, schema)`. The Go reader must have registered
  every composite type it receives this way except slices of basic types,
  which Go registers itself. A struct decoded from an interface keeps its
  registered name as `go_name` and re-encodes as it came. Any other value
  decoded from an interface is the plain value, without its Go name, so it
  needs the name again to be re-encoded into an interface, unless it was
  decoded with `wrap_interfaces=True`, which returns every interface value as
  a `GobInterface` that re-encodes as it came.
- **No pointer types.** Go pointers are transparent in gob (`*Point` encodes
  identically to `Point`), so pygob does not model them.
- **No channel, function, or unexported fields.** Go's `encoding/gob` rejects
  these itself; pygob follows suit.
- **A top-level array decodes to a plain `list`.** Go's `[3]int` decodes to a
  3-element `list`, which encodes as a slice unless `array_length` is given.
  An array inside a struct keeps its length in the decoded schema
  (`ArrayOf`), and an array map key decodes to a `tuple`, so both re-encode as
  arrays.
- **Map keys distinct in Go must stay distinct in Python.** A Go map can
  hold keys that differ in Go but would be equal in Python: in a
  `map[interface{}]T`, `true`, `1` and `1.0` (Python's `True == 1 == 1.0`, with
  equal hashes), or `int(1)`, `int64(1)` and `uint(1)`, which all decode to the
  Python `int` 1; with `DEFAULT_CODECS`, `time.Time` keys at one instant in two
  zones, or less than a microsecond apart, since a `datetime` compares instants
  and holds microseconds; and string keys that are not valid UTF-8, decoded
  with `string_errors="replace"`. Rather than lose entries, the decoder raises
  `GobDecodeError` for such a map, saying how many keys would collapse and
  what keeps them apart: `wrap_interfaces=True` for interface keys (each is a
  `GobInterface` holding its Go type's name, so `int(1)`, `int64(1)`, `true`
  and `1.0` are four keys), decoding without codecs for time keys (a
  `GobEncoded` holds the exact bytes), and `string_errors="surrogateescape"`
  (or the strict default) for strings. A stream that sends one key twice, which
  no Go map can, is refused the same way.
- **Map ordering is not stable.** Go map iteration order is random, so
  byte-level comparison of map-containing streams is meaningless. Compare
  decoded values.
- **Integers are 64-bit on the wire.** Python's `int` is unbounded; Go's are not.
  The encoder refuses an `int` outside int64 (or uint64, for a `uint` field) with
  `GobEncodeError`, since Go's decoder refuses one. The decoder accepts a wider
  integer from a stream another writer produced, as a pygob extension.
- **`time.Duration` decodes as `int`.** Nothing on the wire marks it; see
  [Custom & Named Types](07-custom-types.md#timeduration).
- **Schema evolution is safe.** Unknown fields arriving from Go are ignored;
  missing fields decode as zero. This is a gob protocol guarantee that pygob
  inherits rather than implements.

## Exceptions

```
GobError (base)
├── GobDecodeError   truncated stream, unknown type id, malformed data, too deep
│   └── EndOfStreamError   the stream ended cleanly, where a value would begin
└── GobEncodeError   unsupported type, missing registration, schema error
```

```python
import pygob
from pygob import GobError, GobDecodeError, GobEncodeError

bad_bytes = b"\x03\x04\x00"   # a message cut short
try:
    pygob.decode(bad_bytes)
except GobDecodeError as e:
    print("decode failed:", e)
```

Catching `GobError` catches both.
