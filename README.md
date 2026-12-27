# pygob

A pure-Python encoder and decoder for Go's [`encoding/gob`](https://pkg.go.dev/encoding/gob) binary serialization format. No dependencies beyond the standard library.

pygob is a port of `encoding/gob` that interoperates with Go both ways, within the limits stated in [Decoding Values](docs/03-decoding.md#limits) and under [Limitations](#limitations): a stream Go's encoder writes decodes in Python, and a stream pygob writes decodes in Go. Its tests check both directions against Go itself. To look inside a gob stream without writing code, see [gobspect](https://github.com/codepuke/gobspect) and its command-line tool, [gq](https://github.com/codepuke/gobspect/blob/main/cmd/gq/docs/00-overview.md). The full documentation is in [docs/](docs/00-overview.md).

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
pip install git+https://github.com/codepuke/pygob@v0.2.0
```

Or with [uv](https://docs.astral.sh/uv/):

```bash
uv add git+https://github.com/codepuke/pygob --tag v0.2.0
```

Each [GitHub release](https://github.com/codepuke/pygob/releases) also has a wheel and an sdist attached. pip and uv install either one from its URL, or from a downloaded file:

```bash
pip install https://github.com/codepuke/pygob/releases/download/v0.2.0/pygob-0.2.0-py3-none-any.whl
```

pygob is typed: the package ships a `py.typed` marker, and its annotations pass `mypy --strict`.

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
    Location: Point    # nested struct: its schema is derived too

buf = io.BytesIO()
enc = Encoder(buf)
enc.encode(Point(X=22, Y=33))
enc.encode(Person(Name="Alice", Age=30, Location=Point(X=10, Y=20)))
```

### 3. GobStruct (decode → re-encode)

`GobStruct` instances carry their schema internally, so decoded values can be re-encoded without any additional setup. That includes interface fields holding structs, which keep their Go names (`go_name`); an interface field holding any other value decodes to the plain value, and needs a `GobInterface` to be re-encoded, unless it was decoded with `wrap_interfaces=True` (see [Interface values](#interface-values)).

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

Scalars encode and decode as native Python types. Use `UInt` to force unsigned integer encoding. Every value is checked against the Go kind it goes in: a `bool` field takes only a `bool`, an `int` field an `int` (not a `bool`) within int64, a struct a `dict` with no keys its schema lacks, and so on; anything else raises `GobEncodeError` naming where the value is (see [What each field takes](docs/02-encoding.md#what-each-field-takes)).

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

# Slice of structs: provide elem_type
PointSchema = Schema("Point", X=GOB_INT, Y=GOB_INT)
encode([{"X": 1, "Y": 2}, {"X": 3, "Y": 4}], elem_type=PointSchema)

# Map with struct values
encode({"origin": {"X": 0, "Y": 0}}, elem_type=PointSchema)

# Empty collections require explicit types
encode([], elem_type=GOB_INT)                  # []int{}
encode({}, key_type=GOB_STRING, elem_type=GOB_INT)   # map[string]int{}
```

A map key decodes in hashable form, since a `dict` key must be hashable: a struct key (Go `map[Point]int`) as a `FrozenGobStruct`, which reads like a `GobStruct` and equals one but cannot change, and an array key (`map[[2]int]string`) as a `tuple`. A key struct's `*[]T` or `*map[K]V` field holds a `tuple` or a `FrozenMap`, a hashable read-only mapping. The encoder accepts both, so a decoded map re-encodes as it is. Go sends a struct type first reached as a map key with an empty name, so build a lookup key from the decoded key's `gob_type`, or take one from iterating over the map.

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

Every descriptor a schema field takes (a `GOB_*` constant, a `Schema`, `SliceOf`, `MapOf`, `ArrayOf`, `Marshaler` or `SemanticType`) is a `pygob.FieldType`, the type to annotate your own code with. A collection that contains itself, such as Go's `type S []S`, takes its element as a callable: `S: SliceOf = SliceOf(lambda: S)` (see [Recursive types](docs/02-encoding.md#recursive-types)).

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

For encoding or decoding multiple values to the same stream, as Go's `encoding/gob` is designed to do, use `Encoder` and `Decoder` directly:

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
p1 = dec.decode()   # GobStruct('Point', X=1, Y=2)
p2 = dec.decode()   # GobStruct('Point', X=3, Y=4)
```

`decode()` raises `EndOfStreamError` when the stream is exhausted. To read until end-of-stream, wrap in a try/except:

```python
import io
from pygob import Decoder, EndOfStreamError, encode

buf = io.BytesIO(encode(1) + encode(2) + encode(3))   # a stream of three values
dec = Decoder(buf)
records = []
try:
    while True:
        records.append(dec.decode())
except EndOfStreamError:
    pass  # stream exhausted; a truncated stream raises GobDecodeError
```

`EndOfStreamError` subclasses `GobDecodeError`, and only a stream that stops exactly where a new value would begin raises it. A stream cut anywhere else raises a plain `GobDecodeError`. A framing error (a corrupt message length, or a stream cut inside a message) is fatal: every later `decode()` raises `GobDecodeError` naming it, never `EndOfStreamError`. An error inside a well-framed message spoils only that value.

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

For **Python→Go encoding**, the encoder must write the name the Go reader registered the type under: `main.Point` for `gob.Register(Point{})` in package `main`, `*main.Point` for `gob.Register(&Point{})`. A struct goes in under its `go_name` if it has one, so a decoded struct re-encodes as it came; else under the name `Encoder.register` gave its schema's type (a schema with the same name and the same fields in the same order); else under its bare schema name, which Go accepts only after `gob.RegisterName("Point", Point{})`. The value must be a struct that carries its schema (a `GobStruct`, a `FrozenGobStruct` or an `@gobstruct` instance), since a plain dict does not say which type it is:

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
from pygob import gobstruct, schema_of, Encoder, Schema, GOB_STRING, GOB_INTERFACE

@gobstruct("Point")
@dataclass
class Point:
    X: int
    Y: int

ContainerSchema = Schema("Container", Name=GOB_STRING, Value=GOB_INTERFACE)
buf = io.BytesIO()
enc = Encoder(buf)
enc.register("main.Point", schema_of(Point))   # the class's schema, typed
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

A nil interface decodes as `None`, and `None` encodes as one, in a field, an element, a map key or value, and at the top level (`encode(None)` writes what Go's `Encode(&x)` does for a nil `x`): Go's `map[any]int{nil: 1, "a": 2}` decodes to `{None: 1, 'a': 2}`, and encodes back from `{None: 1, GobInterface("string", GOB_STRING, "a"): 2}`. A top-level collection holding a `None` or a `GobInterface` is a collection of interfaces, so Go's `[]any{nil, 1}` decoded with `wrap_interfaces=True` re-encodes as it came.

To keep every Go name, decode with `wrap_interfaces=True` (on `Decoder` or `decode()`): every interface value that is not nil, at any depth and at the top level, then decodes to a `GobInterface` holding the name the stream sent, its concrete type's descriptor and the value, and re-encodes as it came, under the same name:

```python
import pygob
from pygob import GobInterface, Schema, GOB_FLOAT, GOB_INTERFACE, GOB_STRING

# Go: Container{Name: "temp", Value: Celsius(21.5)}, with gob.Register(Celsius(0))
ContainerSchema = Schema("Container", Name=GOB_STRING, Value=GOB_INTERFACE)
data = pygob.encode({"Name": "temp", "Value": GobInterface("main.Celsius", GOB_FLOAT, 21.5)}, schema=ContainerSchema)

print(pygob.decode(data).Value)                         # 21.5
print(pygob.decode(data, wrap_interfaces=True).Value)   # GobInterface('main.Celsius', 4, 21.5)
```

A value a codec decoded (a `datetime` from `time.Time`, with `DEFAULT_CODECS`) re-encodes only through the same codec; decode without codecs for an exact round trip. Interface map keys that differ in Go but are equal in Python (`int(1)`, `int64(1)`, `true`, `1.0`) stay distinct as wrapped keys.

## GobEncoder / BinaryMarshaler types

Go types implementing `GobEncoder`, `BinaryMarshaler`, or `TextMarshaler` (e.g. `time.Time`, `uuid.UUID`) decode as `GobEncoded(type_name, data, kind)`, where `kind` is `"gob"`, `"binary"` or `"text"`. Go prefers `GobEncoder`, then `BinaryMarshaler`, so `time.Time`, which implements both, is `"gob"`; Go itself never writes or reads the text kind ([golang.org/issue/6760](https://go.dev/issue/6760)). The encoder writes a `GobEncoded` back verbatim, with its kind, so such values round-trip exactly. pygob ships built-in codecs for the most common types.

### Built-in codecs

```python
import pygob

# Enable all built-in codecs at construction time (recommended)
with open("data.gob", "rb") as f:
    dec = pygob.Decoder(f, codecs=pygob.DEFAULT_CODECS)
    t = dec.decode()   # time.Time → datetime.datetime, uuid.UUID → uuid.UUID

# Or with the convenience function
with open("data.gob", "rb") as f:
    t = pygob.decode(f.read(), codecs=pygob.DEFAULT_CODECS)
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
import uuid
from datetime import datetime, timezone
import pygob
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

The time codec accepts exactly what Go's `time.Time.UnmarshalBinary` accepts (15-byte version 1, and 16-byte version 2 for zone offsets with seconds); anything else raises `GobDecodeError`. A valid time that `datetime` cannot hold (a year outside 1-9999, an offset of 24 hours or more) decodes to its `GobEncoded`, which re-encodes unchanged. A custom codec's decode function can do the same by raising `pygob.Unrepresentable`. Encoding, an offset Go cannot write (a fraction of a second, or -60 to -119 seconds, whose minutes would be Go's UTC marker, -1) raises `GobEncodeError`.

Codecs are looked up by the type name the stream sends, and Go does not always send one: it omits it for a marshaler reached through a pointer (a `*time.Time` field, `Encode(&t)`), for map keys and values and for array elements, and once a Go process has sent a type that way, it sends it unnamed everywhere. Such a value decodes to a `GobEncoded` named `""`, which no codec claims. Its bytes are still the type's, so decode them yourself when you know what the field holds, as in `TimeCodec.decode(event.At.data)` (`from pygob.codecs import TimeCodec`). See [Values without a type name](docs/07-custom-types.md#values-without-a-type-name), and gobspect's [opaque types reference](https://github.com/codepuke/gobspect/blob/main/docs/02-opaque-types.md) for when Go sends the name.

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

Go supports named types over primitives: `type Duration int64`, `type Status string`, `type Celsius float64`. These encode as their underlying primitive, and nothing on the wire tells them apart from it, so they decode as the plain primitive. For encoding, `SemanticType` maps the primitive to a richer Python type: `encode` converts for the wire, and `zero` is the Python value that stands for Go's zero value, which the encoder omits. Its `decode` is for your own code to call on a decoded field, as in `GOB_STATUS.decode(user.Status)`:

```python
import enum
from pygob import SemanticType, GOB_STRING, register_semantic_type, Schema, encode, decode

class Status(enum.Enum):
    unset = ""          # Go's zero value for a string type
    active = "active"
    inactive = "inactive"

GOB_STATUS = SemanticType(
    wire_type=GOB_STRING,
    python_type=Status,
    encode=lambda s: s.value,   # Status to str, for the wire
    decode=Status,              # str to Status, when you call it
    zero=Status.unset,
)

# Register so @gobstruct can infer it from annotations
register_semantic_type(Status, GOB_STATUS)

UserSchema = Schema("User", Name=GOB_STRING, Status=GOB_STATUS)
data = encode({"Name": "alice", "Status": Status.active}, schema=UserSchema)

user = decode(data)
print(user.Status)                      # active: the plain string
print(GOB_STATUS.decode(user.Status))   # Status.active
```

`zero` must be the Python value that means Go's zero value (`""`, `0`): a value equal to it is not sent, and Go reads the field as zero. With `register_semantic_type`, `@gobstruct` picks up the annotation automatically:

```python
import enum
from dataclasses import dataclass
from pygob import gobstruct, register_semantic_type, SemanticType, GOB_STRING

class Status(enum.Enum):
    unset = ""
    active = "active"

register_semantic_type(Status, SemanticType(
    wire_type=GOB_STRING, python_type=Status, encode=lambda s: s.value, decode=Status, zero=Status.unset,
))

@gobstruct("User")
@dataclass
class User:
    Name: str
    Status: Status   # resolved to the registered SemanticType
```

`GOB_DURATION` is a built-in `SemanticType`; see below.

### time.Duration

Go's `time.Duration` is a plain `int64` (nanoseconds) on the wire: no BinaryMarshaler, no GobEncoder.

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

The conversion to nanoseconds is exact, and a `timedelta` beyond `time.Duration`'s range (about 292 years either way) raises `GobEncodeError`. A `timedelta` holds microseconds, so the way back drops the nanoseconds below one, truncating toward zero as Go's `Duration.Truncate` does: -1,500 ns is -1 µs.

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
# Python, reading the bytes Go wrote to point.gob
import pygob

with open("point.gob", "rb") as f:
    result = pygob.decode(f.read())
assert result.X == 22
assert result.Y == 33
assert result.gob_type == "Point"
```

### Python encodes, Go decodes

```python
# Python
import pygob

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
from dataclasses import dataclass
import pygob
from pygob import gobstruct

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
| `int` | `int` | `int`, within int64 |
| `uint` | `int` | `UInt(n)`, or an `int` in a `GOB_UINT` field, within uint64 |
| `bool` | `bool` | `bool` |
| `float64` | `float` | `float` |
| `complex128` | `complex` | `complex` |
| `string` | `str` (see `string_errors` for bytes that are not UTF-8) | `str` |
| `[]byte` | `bytes` | `bytes`, `bytearray` or `memoryview` |
| `[]T` | `list` (`tuple` in a map key, which holds one through a pointer field) | `list` or `tuple` (with `elem_type` or schema) |
| `[N]T` | `list` of N elements (`tuple` as a map key); an absent field (Go omits only a nil `*[N]T`) decodes to `None`, like an absent struct field | `list` (with `array_length`), or `tuple`, of exactly N elements |
| `map[K]V` | `dict` (`FrozenMap` in a map key); a nil map and an empty one both decode to `{}` (see below) | `dict` (with `key_type`/`elem_type` or schema); `None` in a field is a nil map |
| `struct` | `GobStruct` (`FrozenGobStruct` as a map key) | `dict+Schema`, `GobStruct`, `FrozenGobStruct`, or `@gobstruct` dataclass |
| `interface{}` | inner value (a struct keeps its `go_name`), or with `wrap_interfaces=True` a `GobInterface(go_name, wire_type, value)` | `GobInterface(go_name, wire_type, value)`, or a struct (see [Interface values](#interface-values)) |
| `GobEncoder` / `BinaryMarshaler` / `TextMarshaler` | `GobEncoded(name, bytes, kind)` or custom type if codec registered; an absent field is `None` (Go omits a zero value and a nil pointer alike) | `GobEncoded`, or a codec's type in a `Marshaler(name, kind)` field or via `encode_gob_encoded()` |
| `time.Time` (with `DEFAULT_CODECS`) | `datetime.datetime` (`GobEncoded` beyond its range) | `datetime` in a `Marshaler("Time", "gob")` field, or `encode_gob_encoded(dt, "Time")` |
| `uuid.UUID` (with `DEFAULT_CODECS`) | `uuid.UUID` | `uuid.UUID` in a `Marshaler("UUID", "binary")` field, or `encode_gob_encoded(u, "UUID")` |
| `time.Duration` | `int` (nanoseconds) | `timedelta` with `GOB_DURATION` in schema |
| any named primitive (e.g. `type Status string`) | underlying primitive | custom Python type with `SemanticType` |

An absent marshaler field (Go leaves out a zero `time.Time` and a nil `*time.Time` alike, and the wire cannot tell them apart) decodes to `None`, with codecs or without, and `None` re-encodes as absent. A zero `datetime` you set yourself is sent where Go would omit it, which Go reads as the zero time anyway.

A nil Go map (or a nil `*map[K]V`) and an empty one both decode to an empty `dict`, and an empty `dict` re-encodes as an empty map, so Go reads a non-nil map back; set the field to `None` to send Go a nil map. An empty slice is left out, as Go leaves out a nil or empty one.

## Limitations

- **`interface{}` encoding needs the Go type's name, and decoding keeps it only for structs unless asked.** Decoding needs no registration: the gob stream embeds inline type definitions that are fully self-describing. To encode a value into an interface, wrap it in `GobInterface(go_name, wire_type, value)`; a struct can go in as it is, under its `go_name`, the name `encoder.register(go_name, schema)` gave it, or its bare name. The Go reader must `gob.Register` every type it receives in an interface, except the basic types and slices of them, which Go registers itself. A struct decoded from an interface keeps its registered name as `go_name`, so it re-encodes as it came; any other value decoded from an interface is the plain value, without its Go name, and needs a `GobInterface` again to go back into one, unless it was decoded with `wrap_interfaces=True`, which returns every interface value as a `GobInterface`.
- **No pointer types.** Go pointers are transparent in gob (a `*Point` encodes identically to `Point`). pygob does not model pointers.
- **No channel, function, or unexported fields.** Go's `encoding/gob` itself rejects these; pygob follows suit.
- **Array length not preserved on decoded values.** Go `[3]int` decodes to a Python `list` of 3 elements; the fixed-length annotation is lost (but re-encoding with the correct schema restores it).
- **Map keys distinct in Go must stay distinct in Python.** A Go map can hold keys that differ in Go but would be equal in Python: `true`, `1` and `1.0` in a `map[interface{}]T` (Python's `True == 1 == 1.0`), or `int(1)`, `int64(1)` and `uint(1)`, which all decode to the Python `int` 1; `time.Time` keys at one instant in two zones, or under a microsecond apart, decoded to `datetime` with `DEFAULT_CODECS`; string keys that are not valid UTF-8, with `string_errors="replace"`. Rather than lose entries, the decoder raises `GobDecodeError` for such a map and names the remedy: `wrap_interfaces=True` keeps interface keys apart (each is a `GobInterface` holding its Go type's name), decoding without codecs keeps time keys apart, and `string_errors="surrogateescape"` keeps every string distinct.
- **Strings that are not UTF-8 are an error by default.** A Go `string` may hold any bytes. Pass `string_errors="surrogateescape"` to `Decoder` or `decode()` to keep them (the encoder writes them back unchanged), or `string_errors="replace"` for U+FFFD.
- **Map ordering.** Go map iteration order is random, so byte-level comparison of map-containing gob streams is not reliable. Decode and compare values instead.
- **Integers are 64-bit on the wire.** Python `int` is unbounded; Go's are not. The encoder refuses an `int` outside int64 (uint64 for a `uint` field), since Go's decoder would; the decoder accepts a wider one from another writer, as a pygob extension.
- **`time.Duration` decodes as `int`.** Go `time.Duration` is a plain `int64` (nanoseconds) on the wire, with no marshaler. When decoding Go-generated gob without a schema, Duration fields arrive as Python `int`. Use `pygob.codecs.duration_to_timedelta()` to convert. For encoding, annotate the schema field with `GOB_DURATION` (or use a `timedelta` annotation in a `@gobstruct` dataclass) and pygob handles the conversion automatically.
- **Schema evolution.** Adding or removing struct fields is safe: unknown fields from Go are silently ignored; missing fields are filled with zero values. This is a gob protocol guarantee that pygob inherits automatically.

## Exceptions

```python
import pygob
from pygob import GobDecodeError

try:
    pygob.decode(b"\x03\x04\x00")   # a message cut short
except GobDecodeError as e:
    print("decode failed:", e)
```

**Exception hierarchy:**

```
GobError (base)
├── GobDecodeError   (truncated stream, unknown type ID, malformed data, a limit reached)
│   └── EndOfStreamError   (the stream ended cleanly, where a value would begin)
└── GobEncodeError   (unsupported value, value that does not match its schema, no codec or no name)
```

| Exception | When raised |
|---|---|
| `GobDecodeError` | Truncated stream, unknown type ID, malformed data, a string that is not UTF-8 (with the default `string_errors="strict"`), nesting deeper than `max_depth` or Python's recursion limit, struct values that overdraw the zero-value budget, a map whose keys flood one hash (see [Limits](docs/03-decoding.md#limits)), a map whose distinct Go keys would be equal in Python, an interface whose concrete type is an interface, a codec that raises (any exception, as its `__cause__`), any `decode()` after a framing error |
| `EndOfStreamError` | `decode()` called after the last value of a cleanly ended stream |
| `GobEncodeError` | A value of a type pygob cannot encode or cannot infer, a value that does not match its schema or slot (a `bool` for an `int`, an integer outside 64 bits, a key its struct schema lacks), a marshaler value with no codec, a value in an interface with no Go type name or a name over 1,024 bytes, a value nested deeper than `max_depth` (10,000, as the decoder counts) or Python's recursion limit, an exception from a converter or codec |

---

## Developer guide

### Project layout

```
pygob/
├── __init__.py      # Public API, encode() and decode()
├── codec.py         # Unsigned/signed int, float, string, bytes encode/decode
├── wire.py          # Bootstrap type IDs, wireType struct definitions and decoding
├── types.py         # GobStruct, FrozenGobStruct, FrozenMap, Schema, @gobstruct, schema_of,
│                    # UInt, SemanticType, SliceOf, MapOf, ArrayOf, Marshaler, GobEncoded,
│                    # GobInterface, the stream protocols
├── codecs.py        # Built-in codecs (time.Time, uuid.UUID) and Unrepresentable
├── decoder.py       # Decoder: stream framing, type registry, value decoding, limits
├── encoder.py       # Encoder: stream framing, type emission, value encoding
└── py.typed         # Marks the package as typed (PEP 561)

tests/
├── go.mod                 # Go module github.com/codepuke/pygob/tests (run Go commands here)
├── generate_testdata.go   # Go program: generates .gob + .json testdata pairs
├── go_verify/
│   └── main.go            # Go program: reads gob from stdin, returns JSON result
├── samename/              # Go packages a and b, whose struct types share bare names
├── testdata/              # Generated fixtures (.gob + .json pairs, committed)
├── typecheck/             # User programs from the docs, type-checked, never run
├── conftest.py            # Fixtures: testdata loader, go_verify subprocess helper
├── test_decoder.py        # Decoding Go-generated .gob files
├── test_encoder.py        # Encoding, and Python round trips
├── test_go_verify.py      # Cross-validation: Python encodes, Go decodes
├── test_integration.py    # Every fixture against its .json sidecar
├── test_error_handling.py # Malformed and hostile input, the limits
├── test_examples.py       # The snippets shown on codepuke.com
├── test_docs.py           # Every Python block in this README and docs/ runs
├── test_docstrings.py     # Every example in pygob's docstrings runs
├── test_typing.py         # mypy --strict over pygob/ and tests/typecheck/
└── test_*.py              # Codec, wire, types, interfaces, map keys, marshalers, strings,
                           # arrays, same-named types, value checks, omitted fields, depth
```

### Running tests

```bash
uv run pytest                           # all tests
uv run pytest tests/test_codec.py       # one file
uv run pytest -x                        # stop on first failure
uv run pytest tests/test_go_verify.py   # Go cross-validation (requires go on PATH)
uv run mypy                             # strict type check (tests/test_typing.py runs it too)
```

CI ([`.github/workflows/test.yml`](.github/workflows/test.yml)) runs on every push and pull request to `main`, on Python 3.10 with Go installed: `gofmt` and `go vet` over `tests/`, a check that regenerating the fixtures changes none of them, and `uv run --locked pytest`, which includes the Go cross-validation and mypy.

### Regenerating test fixtures

```bash
go -C tests run generate_testdata.go
```

The Go code lives in its own module under `tests/` (`tests/go.mod`), so run Go commands there. This writes `.gob` and `.json` sidecar files to `tests/testdata/`. The output is deterministic, so regenerating changes nothing unless the generator changed. Commit both: the `.gob` files are the ground truth for decoder tests, and the `.json` files describe expected decoded values.

To manually test the Go verifier:

```bash
go -C tests run ./go_verify struct_simple < tests/testdata/struct_simple.gob
# {"ok":true,"value":{"X":22,"Y":33}}
```

### Three layers of validation

1. **Go → Python (decoder tests):** `tests/test_decoder.py` and `tests/test_integration.py` decode Go-generated `.gob` files and assert against the `.json` sidecars. Catches bugs in the Python decoder.

2. **Python → Python (round-trip tests):** `tests/test_encoder.py` encodes a Python value, decodes it back, and asserts values match. Catches asymmetric encoder/decoder bugs, but not symmetric ones.

3. **Python → Go (cross-validation tests):** `tests/test_go_verify.py` and others encode a Python value and pipe the bytes to `go run ./go_verify` in `tests/`. This is the authoritative proof that Python produces Go-compatible output. Tests are skipped (not failed) when Go is not on `PATH`, so they never break CI in Go-free environments.

### Why byte-level comparison is limited to scalars

Go's `encoding/gob` maintains a **global** type registry within a process. Type IDs accumulate across encoder instances: if `generate_testdata.go` encodes `Point` first, then `MixedStruct`, then `NestedStruct`, they get IDs 64, 65, 66 in that process, starting from Go's `firstUserId`, which is 64.

Python's `Encoder` always starts fresh at `FIRST_USER_ID = 65`. Go accepts any type ID from 64 up, so the difference is harmless, but a standalone Python encode of any struct assigns it ID 65, which differs from the ID Go gives the same type.

Consequence: byte-level comparison against Go-generated `.gob` files is reliable only for scalars, which involve no user type IDs. For struct types, maps, slices of structs and nested types, use the `go_verify` cross-validation tests. They pipe Python-encoded bytes into a live Go decoder and are completely unaffected by type ID values.

## Related projects

- [gobts](https://github.com/codepuke/gobts): the TypeScript and JavaScript port.
- [gobdotnet](https://github.com/codepuke/gobdotnet): the C# and .NET port.
- [gobspect](https://github.com/codepuke/gobspect): a Go library that decodes any gob stream without its types, with the [gq](https://github.com/codepuke/gobspect/blob/main/cmd/gq/docs/00-overview.md) command-line tool and a [wire-format reference](https://github.com/codepuke/gobspect/blob/main/docs/03-wire-format.md).
- [encoding/gob](https://pkg.go.dev/encoding/gob): Go's standard library implementation, the authoritative wire format specification.
