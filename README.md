# pygob

A pure-Python encoder and decoder for Go's [`encoding/gob`](https://pkg.go.dev/encoding/gob) binary serialization format. No dependencies beyond the standard library.

Any byte stream produced by Go's `encoding/gob` decodes correctly in Python. Any byte stream produced by pygob decodes correctly in Go.

## Table of Contents

- [Installation](#installation)
- [Quick start](#quick-start)
- [Encoding: three ways to describe structs](#encoding-three-ways-to-describe-structs)
- [Scalar types](#scalar-types)
- [Collection types](#collection-types)
- [Stream-oriented API](#stream-oriented-api)
- [Interface values](#interface-values)
- [GobEncoder / BinaryMarshaler types](#gobencoder--binarymarshaler-types)
- [Named primitive types (SemanticType)](#named-primitive-types-semantictype)
- [Go–Python interchange examples](#gopython-interchange-examples)
- [Type mapping](#type-mapping)
- [Limitations](#limitations)
- [Exceptions](#exceptions)
- [Developer guide](#developer-guide)
- [Related projects](#related-projects)

## Installation

pygob needs Python 3.10 or later. It is not published on PyPI, so don't `pip install pygob`: whatever that name installs is not this project. Install it from GitHub, pinned to a release tag:

```bash
pip install git+https://github.com/codepuke/pygob@v0.1.0
```

Or with [uv](https://docs.astral.sh/uv/):

```bash
uv add git+https://github.com/codepuke/pygob --tag v0.1.0
```

Each [GitHub release](https://github.com/codepuke/pygob/releases) also has a wheel and an sdist attached. pip and uv install either one from its URL, or from a downloaded file:

```bash
pip install https://github.com/codepuke/pygob/releases/download/v0.1.0/pygob-0.1.0-py3-none-any.whl
```

## Quick start

### Decoding gob bytes from Go

```python
import pygob

# Bytes produced by Go's encoding/gob
with open("my_file.gob", "rb") as f:
    gob_bytes = f.read()
value = pygob.decode(gob_bytes)

# Scalars come back as native Python types
# Structs come back as GobStruct (dict-like with attribute access)
print(value.X, value["Y"])   # attribute or dict access
print(dict(value))            # {"X": 22, "Y": 33}
```

### Encoding Python values to gob

```python
import pygob
from pygob import Schema, GOB_INT, GOB_STRING, GOB_FLOAT, GOB_BOOL

PointSchema = Schema("Point", X=GOB_INT, Y=GOB_INT)
gob_bytes = pygob.encode({"X": 22, "Y": 33}, schema=PointSchema)
```

### Round-trip

```python
import pygob
from pygob import Schema, GOB_INT

PointSchema = Schema("Point", X=GOB_INT, Y=GOB_INT)
encoded = pygob.encode({"X": 10, "Y": 20}, schema=PointSchema)
decoded = pygob.decode(encoded)
assert decoded.X == 10
assert decoded.Y == 20
```

## Encoding: three ways to describe structs

### 1. Schema + plain dict

Provide a `Schema` object alongside the dict value. Good for one-off encoding without creating a class.

```python
from pygob import Schema, Encoder, GOB_INT, GOB_STRING, GOB_FLOAT, GOB_BOOL
import io

PersonSchema = Schema("Person", Name=GOB_STRING, Age=GOB_INT, Score=GOB_FLOAT, Active=GOB_BOOL)

buf = io.BytesIO()
enc = Encoder(buf)
enc.encode({"Name": "Alice", "Age": 30, "Score": 9.8, "Active": True}, schema=PersonSchema)
```

### 2. `@gobstruct` dataclass

Attach a gob schema to a dataclass. pygob inspects annotations and builds the schema automatically.

```python
from dataclasses import dataclass
from pygob import gobstruct, Encoder, UInt
import io

@gobstruct("Point")
@dataclass
class Point:
    X: int
    Y: int

@gobstruct("Person")
@dataclass
class Person:
    Name: str
    Age: int
    Location: Point    # nested struct — schema auto-derived

buf = io.BytesIO()
enc = Encoder(buf)
enc.encode(Point(X=22, Y=33))
enc.encode(Person(Name="Alice", Age=30, Location=Point(X=10, Y=20)))
```

### 3. GobStruct (decode → re-encode)

`GobStruct` instances carry their schema internally, so decoded values can be re-encoded without any additional setup.

```python
from pygob import Decoder, Encoder
import io

# Decode a Go-generated gob file
with open("struct_simple.gob", "rb") as f:
    decoded = Decoder(f).decode()  # returns GobStruct

# Re-encode with no extra configuration needed
buf = io.BytesIO()
Encoder(buf).encode(decoded)
```

## Scalar types

Scalars encode and decode as native Python types. Use `UInt` to force unsigned integer encoding.

```python
from pygob import encode, decode, UInt

encode(42)           # signed int
encode(UInt(42))     # unsigned int
encode(3.14)         # float64
encode(True)         # bool
encode("hello")      # string
encode(b"bytes")     # []byte
encode(1+2j)         # complex128
```

## Collection types

```python
from pygob import encode, decode, Schema, SliceOf, MapOf, ArrayOf, GOB_INT, GOB_STRING

# Slice (list)
encode([1, 2, 3])                              # type inferred as []int
encode(["a", "b", "c"])                        # type inferred as []string

# Map (dict)
encode({"one": 1, "two": 2})                   # type inferred as map[string]int

# Array (fixed-length)
encode([10, 20, 30], array_length=3)           # [3]int

# Slice of structs — provide elem_type
PointSchema = Schema("Point", X=GOB_INT, Y=GOB_INT)
encode([{"X": 1, "Y": 2}, {"X": 3, "Y": 4}], elem_type=PointSchema)

# Map with struct values
encode({"origin": {"X": 0, "Y": 0}}, elem_type=PointSchema)

# Empty collections require explicit types
encode([], elem_type=GOB_INT)                  # []int{}
encode({}, key_type=GOB_STRING, elem_type=GOB_INT)   # map[string]int{}
```

A map key decodes in hashable form, since a `dict` key must be hashable: a struct key (Go `map[Point]int`) as a `FrozenGobStruct`, which reads like a `GobStruct` and equals one but cannot change, and an array key (`map[[2]int]string`) as a `tuple`. The encoder accepts both, so a decoded map re-encodes as it is. Go sends a struct type first reached as a map key with an empty name, so build a lookup key from the decoded key's `gob_type`, or take one from iterating over the map.

### Collection descriptors in Schema

When a struct has collection fields, use `SliceOf`, `MapOf`, and `ArrayOf` in the schema:

```python
from pygob import Schema, SliceOf, MapOf, ArrayOf, GOB_INT, GOB_STRING, GOB_FLOAT

StatsSchema = Schema(
    "Stats",
    Scores=SliceOf(GOB_FLOAT),
    Labels=SliceOf(GOB_STRING),
    Lookup=MapOf(GOB_STRING, GOB_INT),
    Coords=ArrayOf(GOB_INT, 3),
)
```

The same descriptors work with `@gobstruct`:

```python
from dataclasses import dataclass
from pygob import gobstruct

@gobstruct("Point")
@dataclass
class Point:
    X: int
    Y: int

@gobstruct("Stats")
@dataclass
class Stats:
    Scores: list[float]
    Labels: list[str]
    Points: list[Point]            # slice of struct
    Lookup: dict[str, int]
```

## Stream-oriented API

For encoding or decoding multiple values to the same stream — as Go's `encoding/gob` is designed to do — use `Encoder` and `Decoder` directly:

```python
from pygob import Encoder, Decoder, Schema, GOB_INT
import io

PointSchema = Schema("Point", X=GOB_INT, Y=GOB_INT)

# Encode multiple values; type definition emitted only once
buf = io.BytesIO()
enc = Encoder(buf)
enc.encode({"X": 1, "Y": 2}, schema=PointSchema)
enc.encode({"X": 3, "Y": 4}, schema=PointSchema)

# Decode multiple values from the same stream
buf.seek(0)
dec = Decoder(buf)
p1 = dec.decode()   # GobStruct(X=1, Y=2)
p2 = dec.decode()   # GobStruct(X=3, Y=4)
```

`decode()` raises `EndOfStreamError` when the stream is exhausted. To read until end-of-stream, wrap in a try/except:

```python
from pygob import Decoder, EndOfStreamError
import io

dec = Decoder(buf)
records = []
try:
    while True:
        records.append(dec.decode())
except EndOfStreamError:
    pass  # stream exhausted; a truncated stream raises GobDecodeError
```

`EndOfStreamError` subclasses `GobDecodeError`, and only a stream that stops exactly where a new value would begin raises it. A stream cut anywhere else raises a plain `GobDecodeError`.

## Interface values

For **Go→Python decoding**, nothing needs registering: the gob stream embeds inline type definitions that are fully self-describing, however deeply interfaces nest. A struct that came out of an interface keeps the name its Go type was registered under, as `go_name`:

```python
from pygob import Decoder

# Go: Container{Name: "box", Value: Point{X: 10, Y: 20}}, with gob.Register(Point{})
with open("container.gob", "rb") as f:
    result = Decoder(f).decode()
print(result.Value.X)         # 10: the concrete type is decoded automatically
print(result.Value.go_name)   # main.Point
```

For **Python→Go encoding**, the encoder must write the name the Go reader registered the type under: `main.Point` for `gob.Register(Point{})` in package `main`, `*main.Point` for `gob.Register(&Point{})`. A struct goes in under its `go_name` if it has one, so a decoded struct re-encodes as it came; else under the name `Encoder.register` gave its schema; else under its bare schema name, which Go accepts only after `gob.RegisterName("Point", Point{})`. The value must be a struct that carries its schema (a `GobStruct`, a `FrozenGobStruct` or an `@gobstruct` instance), since a plain dict does not say which type it is:

```python
import io
from pygob import Encoder, GobStruct, Schema, GOB_INT, GOB_INTERFACE, GOB_STRING

PointSchema = Schema("Point", X=GOB_INT, Y=GOB_INT)
ContainerSchema = Schema("Container", Name=GOB_STRING, Value=GOB_INTERFACE)

buf = io.BytesIO()
enc = Encoder(buf)
enc.register("main.Point", PointSchema)   # what gob.Register(Point{}) registers in package main
point = GobStruct("Point", PointSchema, X=10, Y=20)
enc.encode({"Name": "box", "Value": point}, schema=ContainerSchema)
```

An `@gobstruct("Point")` class has a schema named `Point`, the bare name, so register the Go name against it the same way:

```python
import io
from dataclasses import dataclass
from pygob import gobstruct, Encoder, Schema, GOB_STRING, GOB_INTERFACE

@gobstruct("Point")
@dataclass
class Point:
    X: int
    Y: int

ContainerSchema = Schema("Container", Name=GOB_STRING, Value=GOB_INTERFACE)
buf = io.BytesIO()
enc = Encoder(buf)
enc.register("main.Point", Point.__gob_schema__)
enc.encode({"Name": "box", "Value": Point(X=10, Y=20)}, schema=ContainerSchema)
```

Any other value goes into an interface wrapped in `GobInterface(go_name, wire_type, value)`, which says which Go type it is: a Python `int` could be Go's `int`, `int64` or `time.Duration`. `go_name` is the name Go knows the type by: `reflect.Type.String()` for unnamed types (`int`, `string`, `float64`, `[]int`, `[]uint8` for `[]byte`, `map[string]int`), or the name passed to `gob.Register`. `wire_type` is a field type descriptor, as in a `Schema`. Encoded at the top level, a `GobInterface` is a top-level interface value, as Go's `enc.Encode(&x)` with `x` of type `any` writes one:

```python
import io
from pygob import Encoder, GobInterface, MapOf, Schema, SliceOf, GOB_INT, GOB_INTERFACE, GOB_STRING

ContainerSchema = Schema("Container", Name=GOB_STRING, Value=GOB_INTERFACE)
enc = Encoder(io.BytesIO())
enc.encode({"Name": "count", "Value": GobInterface("int", GOB_INT, 3)}, schema=ContainerSchema)
enc.encode({"Name": "tags", "Value": GobInterface("[]string", SliceOf(GOB_STRING), ["a", "b"])}, schema=ContainerSchema)
enc.encode(GobInterface("map[string]int", MapOf(GOB_STRING, GOB_INT), {"a": 1}))   # Go: var x any; dec.Decode(&x)
```

Go registers the basic types and slices of them itself, but not maps or other composites, so the Go reader must register those: `gob.Register(map[string]int{})`.

A nil interface decodes as `None`, and `None` encodes as one, in a field, an element or a map key: Go's `map[any]int{nil: 1, "a": 2}` decodes to `{None: 1, 'a': 2}`, and encodes back from `{None: 1, GobInterface("string", GOB_STRING, "a"): 2}` with `key_type=GOB_INTERFACE`.

## GobEncoder / BinaryMarshaler types

Go types implementing `GobEncoder`, `BinaryMarshaler`, or `TextMarshaler` (e.g. `time.Time`, `uuid.UUID`) decode as `GobEncoded(type_name, raw_bytes, kind)`, where `kind` is `"gob"`, `"binary"` or `"text"`. The encoder writes a `GobEncoded` back verbatim, with its kind, so such values round-trip exactly. pygob ships built-in codecs for the most common types.

### Built-in codecs

```python
import pygob

# Enable all built-in codecs at construction time (recommended)
with open("data.gob", "rb") as f:
    dec = pygob.Decoder(f, codecs=pygob.DEFAULT_CODECS)
    t = dec.decode()   # time.Time → datetime.datetime, uuid.UUID → uuid.UUID

# Or with the convenience function
t = pygob.decode(data, codecs=pygob.DEFAULT_CODECS)
```

`DEFAULT_CODECS` includes:

| Go type | Python type | Gob type name |
|---------|------------|---------------|
| `time.Time` | `datetime.datetime` | `"Time"` |
| `uuid.UUID` (google/uuid) | `uuid.UUID` | `"UUID"` |

Encoding works symmetrically:

```python
from datetime import datetime, timezone
import io
import uuid
import pygob

buf = io.BytesIO()
enc = pygob.Encoder(buf, codecs=pygob.DEFAULT_CODECS)
enc.encode_gob_encoded(datetime(2009, 11, 10, 23, 0, 0, tzinfo=timezone.utc), "Time")
enc.encode_gob_encoded(uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8"), "UUID")
```

In a struct, describe a marshaler field with `Marshaler(type_name, kind)`. Its value may be a `GobEncoded`, or a value the type's codec encodes. Structs decoded from Go carry these descriptors, so they re-encode with or without codecs:

```python
from pygob import Marshaler, Schema

# Go: type Event struct { At time.Time; ID uuid.UUID }
EventSchema = Schema("Event", At=Marshaler("Time", "gob"), ID=Marshaler("UUID", "binary"))
data = pygob.encode(
    {"At": datetime(2009, 11, 10, 23, 0, tzinfo=timezone.utc),
     "ID": uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")},
    schema=EventSchema,
    codecs=pygob.DEFAULT_CODECS,
)
```

The time codec accepts exactly what Go's `time.Time.UnmarshalBinary` accepts (15-byte version 1, and 16-byte version 2 for zone offsets with seconds); anything else raises `GobDecodeError`. A valid time that `datetime` cannot hold (a year outside 1-9999, an offset of 24 hours or more) decodes to its `GobEncoded`, which re-encodes unchanged. A custom codec's decode function can do the same by raising `pygob.Unrepresentable`.

### Custom codecs

Register a custom decoder for any BinaryMarshaler/GobEncoder type:

```python
import pygob
from pygob import Decoder, Codec
from datetime import datetime

def decode_time(data: bytes) -> datetime:
    # parse Go binary time format
    ...

def encode_time(dt: datetime) -> bytes:
    ...

# Via constructor (preferred)
with open("scalar_time.gob", "rb") as f:
    dec = Decoder(f, codecs={"Time": Codec(decode=decode_time, encode=encode_time)})
    t = dec.decode()

# Or post-construction via register_codec
with open("scalar_time.gob", "rb") as f:
    dec = Decoder(f)
    dec.register_codec("Time", decode_time)
    t = dec.decode()
```

A codec's kind, `marshaler_type`, names the Go method that writes the bytes: `"gob"` (`GobEncoder`, the default), `"binary"` (`BinaryMarshaler`) or `"text"` (`TextMarshaler`). It must match the Go type. The encoder writes values with the codec's kind, and the decoder applies a codec only to values of its kind, so a codec for a `BinaryMarshaler` such as `uuid.UUID` needs `marshaler_type="binary"`, in `Codec(...)` or in `register_codec(...)`; left at the default, it decodes none of the type's values, which stay `GobEncoded`.

## Named primitive types (SemanticType)

Go supports named types over primitives — `type Duration int64`, `type Status string`, `type Celsius float64`. These encode as their underlying primitive on the wire, but the Python side may want a richer representation. Use `SemanticType` to define the mapping:

```python
import enum
from pygob import SemanticType, GOB_STRING, register_semantic_type, Schema, encode

class Status(enum.Enum):
    active = "active"
    inactive = "inactive"

GOB_STATUS = SemanticType(
    wire_type=GOB_STRING,
    python_type=Status,
    encode=lambda s: s.value,   # Status → str for the wire
    decode=Status,              # str → Status when decoding (future)
    zero=Status.active,
)

# Register so @gobstruct can infer it from annotations
register_semantic_type(Status, GOB_STATUS)

UserSchema = Schema("User", Name=GOB_STRING, Status=GOB_STATUS)
data = encode({"Name": "alice", "Status": Status.active}, schema=UserSchema)
```

With `register_semantic_type`, `@gobstruct` picks up the annotation automatically:

```python
from dataclasses import dataclass
from pygob import gobstruct

@gobstruct("User")
@dataclass
class User:
    Name: str
    Status: Status   # resolved to GOB_STATUS via register_semantic_type
```

`GOB_DURATION` is a built-in `SemanticType` — see below.

### time.Duration

Go's `time.Duration` is a plain `int64` (nanoseconds) on the wire — no BinaryMarshaler, no GobEncoder.

**Encoding** (Python→Go): use `GOB_DURATION` in a schema or `@gobstruct` annotation. pygob converts `timedelta` to nanoseconds automatically:

```python
from dataclasses import dataclass
from datetime import timedelta
from pygob import gobstruct, Schema, GOB_DURATION, GOB_STRING, encode

# With Schema + dict
EventSchema = Schema("Event", Name=GOB_STRING, Timeout=GOB_DURATION)
data = encode({"Name": "req", "Timeout": timedelta(seconds=5)}, schema=EventSchema)

# With @gobstruct
@gobstruct("Event")
@dataclass
class Event:
    Name: str
    Timeout: timedelta   # timedelta annotation → GOB_DURATION automatically

data = encode(Event(Name="req", Timeout=timedelta(seconds=5)))
```

**Decoding** (Go→Python): Duration fields arrive as plain `int` (nanoseconds). Use the conversion helpers:

```python
from pygob.codecs import duration_to_timedelta, timedelta_to_duration
from datetime import timedelta

td = duration_to_timedelta(5_000_000_000)        # 5s → timedelta(seconds=5)
ns = timedelta_to_duration(timedelta(minutes=1)) # → 60_000_000_000
```

## Go–Python interchange examples

These examples are validated by the project's cross-validation test suite (`tests/test_go_verify.py`), which encodes values in Python and decodes them with a live Go program.

### Go encodes, Python decodes

```go
// Go
type Point struct{ X, Y int }
var buf bytes.Buffer
enc := gob.NewEncoder(&buf)
enc.Encode(Point{22, 33})
```

```python
# Python
result = pygob.decode(buf_bytes)
assert result.X == 22
assert result.Y == 33
assert result.gob_type == "Point"
```

### Python encodes, Go decodes

```python
# Python
PointSchema = pygob.Schema("Point", X=pygob.GOB_INT, Y=pygob.GOB_INT)
data = pygob.encode({"X": 22, "Y": 33}, schema=PointSchema)
```

```go
// Go
type Point struct{ X, Y int }
var p Point
gob.NewDecoder(bytes.NewReader(data)).Decode(&p)
// p == Point{22, 33}
```

### Nested structs

```python
@gobstruct("Point")
@dataclass
class Point:
    X: int
    Y: int

@gobstruct("NestedStruct")
@dataclass
class NestedStruct:
    Label: str
    Origin: Point

data = pygob.encode(NestedStruct(Label="origin", Origin=Point(X=0, Y=0)))
```

```go
type NestedStruct struct {
    Label  string
    Origin Point
}
var ns NestedStruct
gob.NewDecoder(bytes.NewReader(data)).Decode(&ns)
```

## Type mapping

| Go type | Python type (decoded) | Python type (encoded) |
|---|---|---|
| `int` | `int` | `int` |
| `uint` | `int` | `UInt(n)` |
| `bool` | `bool` | `bool` |
| `float64` | `float` | `float` |
| `complex128` | `complex` | `complex` |
| `string` | `str` (see `string_errors` for bytes that are not UTF-8) | `str` |
| `[]byte` | `bytes` | `bytes` |
| `[]T` | `list` | `list` (with `elem_type` or schema) |
| `[N]T` | `list` (`tuple` as a map key) | `list` (with `array_length`), or `tuple` |
| `map[K]V` | `dict` | `dict` (with `key_type`/`elem_type` or schema) |
| `struct` | `GobStruct` (`FrozenGobStruct` as a map key) | `dict+Schema`, `GobStruct`, `FrozenGobStruct`, or `@gobstruct` dataclass |
| `interface{}` | inner value (a struct keeps its `go_name`) | `GobInterface(go_name, wire_type, value)`, or a struct (see [Interface values](#interface-values)) |
| `GobEncoder` / `BinaryMarshaler` / `TextMarshaler` | `GobEncoded(name, bytes, kind)` or custom type if codec registered | `GobEncoded`, or a codec's type in a `Marshaler(name, kind)` field or via `encode_gob_encoded()` |
| `time.Time` (with `DEFAULT_CODECS`) | `datetime.datetime` (`GobEncoded` beyond its range) | `datetime` in a `Marshaler("Time", "gob")` field, or `encode_gob_encoded(dt, "Time")` |
| `uuid.UUID` (with `DEFAULT_CODECS`) | `uuid.UUID` | `uuid.UUID` in a `Marshaler("UUID", "binary")` field, or `encode_gob_encoded(u, "UUID")` |
| `time.Duration` | `int` (nanoseconds) | `timedelta` with `GOB_DURATION` in schema |
| any named primitive (e.g. `type Status string`) | underlying primitive | custom Python type with `SemanticType` |

## Limitations

- **`interface{}` encoding needs the Go type's name, and decoding keeps it only for structs.** Decoding needs no registration: the gob stream embeds inline type definitions that are fully self-describing. To encode a value into an interface, wrap it in `GobInterface(go_name, wire_type, value)`; a struct can go in as it is, under its `go_name`, the name `encoder.register(go_name, schema)` gave it, or its bare name. The Go reader must `gob.Register` every type it receives in an interface, except the basic types and slices of them, which Go registers itself. A struct decoded from an interface keeps its registered name as `go_name`, so it re-encodes as it came; any other value decoded from an interface is the plain value, without its Go name, and needs a `GobInterface` again to go back into one.
- **No pointer types.** Go pointers are transparent in gob (a `*Point` encodes identically to `Point`). pygob does not model pointers.
- **No channel, function, or unexported fields.** Go's `encoding/gob` itself rejects these; pygob follows suit.
- **Array length not preserved on decoded values.** Go `[3]int` decodes to a Python `list` of 3 elements; the fixed-length annotation is lost (but re-encoding with the correct schema restores it).
- **Distinct Go map keys can collapse into one.** A Go `map[interface{}]T` can hold keys that differ in Go but are equal in Python: `true`, `1` and `1.0` (Python's `True == 1 == 1.0`, with equal hashes), or `int(1)`, `int64(1)` and `uint(1)`, which all decode to the Python `int` 1. So do string keys that are not valid UTF-8, when decoded with `string_errors="replace"`. Such entries share one `dict` key, and the last one decoded wins.
- **Strings that are not UTF-8 are an error by default.** A Go `string` may hold any bytes. Pass `string_errors="surrogateescape"` to `Decoder` or `decode()` to keep them (the encoder writes them back unchanged), or `string_errors="replace"` for U+FFFD.
- **Map ordering.** Go map iteration order is random, so byte-level comparison of map-containing gob streams is not reliable. Decode and compare values instead.
- **Arbitrary-precision integers.** Python `int` is unbounded; gob is bounded to 64-bit integers. Values exceeding 64 bits will decode correctly in Python but will not be accepted by a standard Go decoder.
- **`time.Duration` decodes as `int`.** Go `time.Duration` is a plain `int64` (nanoseconds) on the wire — no BinaryMarshaler, no GobEncoder. When decoding Go-generated gob without a schema, Duration fields arrive as Python `int`. Use `pygob.codecs.duration_to_timedelta()` to convert. For encoding, annotate the schema field with `GOB_DURATION` (or use a `timedelta` annotation in a `@gobstruct` dataclass) and pygob handles the conversion automatically.
- **Schema evolution.** Adding or removing struct fields is safe: unknown fields from Go are silently ignored; missing fields are filled with zero values. This is a gob protocol guarantee that pygob inherits automatically.

## Exceptions

```python
from pygob import GobError, GobDecodeError, GobEncodeError

try:
    pygob.decode(bad_bytes)
except GobDecodeError as e:
    print("decode failed:", e)
```

**Exception hierarchy:**

```
GobError (base)
├── GobDecodeError   (truncated stream, unknown type ID, malformed data, nesting too deep)
│   └── EndOfStreamError   (the stream ended cleanly, where a value would begin)
└── GobEncodeError   (unsupported type, missing required fields, schema error)
```

| Exception | When raised |
|---|---|
| `GobDecodeError` | Truncated stream, unknown type ID, malformed data, a string that is not UTF-8 (with the default `string_errors="strict"`), nesting deeper than `max_depth` or Python's recursion limit, struct values that overdraw the zero-value budget (see [Limits](docs/03-decoding.md#limits)) |
| `EndOfStreamError` | `decode()` called after the last value of a cleanly ended stream |
| `GobEncodeError` | Type mismatch, missing required fields |

---

## Developer guide

### Project layout

```
pygob/
├── __init__.py      # Public API
├── codec.py         # Unsigned/signed int, float, string, bytes encode/decode
├── wire.py          # Bootstrap type IDs, wireType struct definitions and decoding
├── types.py         # GobStruct, FrozenGobStruct, Schema, @gobstruct, UInt, SemanticType,
│                    # SliceOf, MapOf, ArrayOf, Marshaler, GobEncoded, GobInterface
├── codecs.py        # Built-in codecs (time.Time, uuid.UUID) and Unrepresentable
├── decoder.py       # Decoder: stream framing, type registry, value decoding
└── encoder.py       # Encoder: stream framing, type emission, value encoding

tests/
├── go.mod                 # Go module github.com/codepuke/pygob/tests (run Go commands here)
├── generate_testdata.go   # Go program: generates .gob + .json testdata pairs
├── go_verify/
│   └── main.go            # Go program: reads gob from stdin, returns JSON result
├── testdata/              # Generated fixtures (.gob + .json pairs, committed)
├── conftest.py            # Fixtures: testdata loader, go_verify subprocess helper
├── test_codec.py          # Low-level encode/decode (uint, int, float, …)
├── test_decoder.py        # Full message decoding against Go-generated .gob files
├── test_encoder.py        # Encoding + Python round-trip tests
├── test_go_verify.py      # Cross-validation: Python encodes → Go decodes
└── test_types.py          # GobStruct, Schema, @gobstruct, SliceOf/MapOf/ArrayOf
```

### Running tests

```bash
uv run pytest                           # all tests
uv run pytest tests/test_codec.py       # one file
uv run pytest -x                        # stop on first failure
uv run pytest tests/test_go_verify.py   # Go cross-validation (requires go on PATH)
```

### Regenerating test fixtures

```bash
go -C tests run generate_testdata.go
```

The Go code lives in its own module under `tests/` (`tests/go.mod`), so run Go commands there. This writes `.gob` and `.json` sidecar files to `tests/testdata/`. The output is deterministic, so regenerating changes nothing unless the generator changed. Commit both — the `.gob` files are the ground truth for decoder tests, and the `.json` files describe expected decoded values.

To manually test the Go verifier:

```bash
go -C tests run ./go_verify struct_simple < tests/testdata/struct_simple.gob
# {"ok":true,"value":{"X":22,"Y":33}}
```

### Three layers of validation

1. **Go → Python (decoder tests):** `tests/test_decoder.py` decodes Go-generated `.gob` files and asserts against the `.json` sidecars. Catches bugs in the Python decoder.

2. **Python → Python (round-trip tests):** `tests/test_encoder.py` encodes a Python value, decodes it back, and asserts values match. Catches asymmetric encoder/decoder bugs — but not symmetric ones.

3. **Python → Go (cross-validation tests):** `tests/test_go_verify.py` encodes a Python value and pipes the bytes to `go run ./go_verify` in `tests/`. This is the authoritative proof that Python produces Go-compatible output. Tests are skipped (not failed) when Go is not on `PATH`, so they never break CI in Go-free environments.

### Why byte-level comparison is limited to scalars and struct_simple

Go's `encoding/gob` maintains a **global** type registry within a process. Type IDs accumulate across encoder instances: if `generate_testdata.go` encodes `Point` first, then `MixedStruct`, then `NestedStruct`, they get IDs 64, 65, 66 in that process, starting from Go's `firstUserId`, which is 64.

Python's `Encoder` always starts fresh at `FIRST_USER_ID = 65`. Go accepts any type ID from 64 up, so the difference is harmless, but a standalone Python encode of any struct assigns it ID 65, which differs from the ID Go gives the same type.

Consequence: byte-level comparison against Go-generated `.gob` files is reliable for:
- All scalars (no user type IDs involved)

For all other struct types, maps, slices of structs, and nested types, use the `go_verify` cross-validation tests. They pipe Python-encoded bytes into a live Go decoder and are completely unaffected by type ID values.

### Cross-language design intent

pygob's type descriptor model — `SliceOf`, `MapOf`, `ArrayOf`, `GOB_INT`, `GOB_STRING`, etc. — is designed to map cleanly to generic types in statically-typed languages. The goal is that sister libraries in C# and TypeScript use the same names and concepts:

| Concept | Python | TypeScript | C# |
|---|---|---|---|
| Slice descriptor | `SliceOf(GOB_INT)` | `SliceOf<GobType>` | `SliceOf<int>` |
| Map descriptor | `MapOf(GOB_STRING, GOB_INT)` | `MapOf<K, V>` | `MapOf<TKey, TValue>` |
| Unsigned int | `UInt(n)` (subclasses `int`) | branded `UInt` number | native `uint` |
| Schema | `Schema("Point", X=GOB_INT)` | `Schema` class | `Schema` class |

The mental model transfers directly across languages: the concept is the same, the idiom is language-native.

## Related projects

- [gobdotnet](https://github.com/codepuke/gobdotnet) — C# port, shares testdata and the same mental model.
- [encoding/gob](https://pkg.go.dev/encoding/gob) — Go's standard library implementation, the authoritative wire format specification.
