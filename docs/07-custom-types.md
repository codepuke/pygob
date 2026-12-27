---
title: Custom & Named Types
---

# Custom & Named Types

Go has two ways to put a type on the wire that is not one of gob's built-ins:
implement a marshaler interface, or define a named type over a primitive. pygob
handles each differently, because they look different on the wire.

## `GobEncoder` / `BinaryMarshaler` / `TextMarshaler`

Types implementing one of these interfaces, of which `time.Time` and
`uuid.UUID` are the common ones, appear on the wire as an opaque byte blob
tagged with a type name. Without a codec, pygob decodes them to
`GobEncoded(type_name, data, kind)`, where `kind` says which interface wrote
the bytes: `"gob"` for `GobEncoder`, `"binary"` for `BinaryMarshaler`, `"text"`
for `TextMarshaler`. Go prefers `GobEncoder`, then `BinaryMarshaler`, so
`time.Time`, which implements both, is `"gob"`. Go itself never uses the text
kind: its encoder sends a type that implements only `TextMarshaler` as a plain
struct, and its decoder refuses a text-kind value
([golang.org/issue/6760](https://go.dev/issue/6760)); pygob reads and writes it
for other gob implementations.

The encoder writes a `GobEncoded` back with the same kind and the same bytes,
without consulting any codec, so the value round-trips exactly. A `GobEncoded`
is immutable and hashable, so it can also be a `dict` key.

### Built-in codecs

`DEFAULT_CODECS` turns the two most common types into their Python equivalents:

| Go type | Python type | Gob type name |
|---------|-------------|---------------|
| `time.Time` | `datetime.datetime` | `"Time"` |
| `uuid.UUID` (google/uuid) | `uuid.UUID` | `"UUID"` |

```python
import pygob

with open("data.gob", "rb") as f:
    dec = pygob.Decoder(f, codecs=pygob.DEFAULT_CODECS)
    t = dec.decode()   # datetime.datetime, not GobEncoded

# Or with the one-shot function
with open("data.gob", "rb") as f:
    t = pygob.decode(f.read(), codecs=pygob.DEFAULT_CODECS)
```

Encoding is symmetric, but the type name must be given explicitly, since one
Python type could correspond to several Go marshaler types:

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

The full round trip for each built-in codec:

:::examples time-values

:::examples uuid-values

The time codec accepts exactly what Go's `time.Time.UnmarshalBinary` accepts:
version 1 at exactly 15 bytes, and version 2 at exactly 16, which Go writes for
a zone offset that is not a whole number of minutes (the local mean time of
historical zones). Anything else raises `GobDecodeError`. A valid time that
`datetime` cannot hold, such as one in the year 20000 or with a zone offset of
24 hours or more, decodes to its `GobEncoded` instead, so decoding succeeds and
the value re-encodes unchanged. Two things do not survive the trip into a
`datetime`: nanoseconds below a microsecond, and the difference between UTC and
a fixed zero offset, which both come back as UTC. Nor does the zone, for
equality: two `datetime`s at one instant in different zones are equal. So a map
whose `time.Time` keys (or keys holding one) are distinct in Go but would be
equal as `datetime`s, one instant in two zones or two times under a
microsecond apart, is a `GobDecodeError` with `DEFAULT_CODECS`, rather than a
map with an entry lost; decode it without codecs to keep every key as the
`GobEncoded` Go wrote.

Encoding goes the other way: a `datetime` whose offset has seconds becomes
version 2, as in Go, and an offset Go cannot write raises `GobEncodeError`.
That is an offset with a fraction of a second, or one from -60 to -119 seconds,
whose whole minutes would be -1, which the format reserves for UTC.

### Values without a type name

Codecs are looked up by the type name the stream sends, and Go does not always
send one. It omits the name for a marshaler reached through a pointer (a
`*time.Time` field, or `Encode(&t)`), for map keys and values, and for array
elements. Worse, gob caches names process-wide: once a Go process has sent a
type one of those ways, it sends that type unnamed everywhere after, in every
stream. Such a value decodes to a `GobEncoded` whose `type_name` is `""`, and
no codec claims it, `DEFAULT_CODECS` included.

The bytes are still the type's, so a codec's decode function turns them into
the Python value when you know what the field holds:

```python
import io
from datetime import datetime, timezone
import pygob
from pygob import GobEncoded, Marshaler, Schema
from pygob.codecs import TimeCodec

# Go: type PtrEvent struct { At *time.Time }. The time arrives with no name.
when = datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
data = pygob.encode(
    {"At": GobEncoded("", TimeCodec.encode(when), "gob")},
    schema=Schema("PtrEvent", At=Marshaler("", "gob")),
)

event = pygob.decode(data, codecs=pygob.DEFAULT_CODECS)
print(event.At.type_name == "")          # True: no codec matched
print(TimeCodec.decode(event.At.data))   # 2024-01-02 03:04:05+00:00
```

The `GobEncoded` re-encodes as it came, so leaving it alone is safe too.
gobspect's [opaque types reference](https://github.com/codepuke/gobspect/blob/main/docs/02-opaque-types.md)
details when Go sends the name and when it does not.

### Marshaler fields in a struct

Inside a struct, describe a marshaler field with `Marshaler(type_name, kind)`.
Its value may be a `GobEncoded` of that type, or anything the codec registered
under `type_name` can encode:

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
event = pygob.decode(data, codecs=pygob.DEFAULT_CODECS)
print(event.At.year)   # 2009
```

The kind must match the Go type: `"gob"` for `time.Time`, which gob encodes
with its `GobEncoder`, and `"binary"` for `uuid.UUID`, a `BinaryMarshaler`. Go
refuses a stream that says otherwise. A struct decoded from Go already
describes its marshaler fields this way, so it re-encodes as it came, with
codecs or without.

### Custom codecs

Any marshaler type can be given a codec. Pass them at construction, or register
a decoder after the fact:

```python
import pygob
from pygob import Decoder, Codec
from datetime import datetime

def decode_time(data: bytes) -> datetime:
    ...   # parse Go's binary time format

def encode_time(dt: datetime) -> bytes:
    ...

# Via constructor (preferred: applies to every value on the stream)
with open("scalar_time.gob", "rb") as f:
    dec = Decoder(f, codecs={"Time": Codec(decode=decode_time, encode=encode_time)})
    t = dec.decode()

# Or post-construction, decode side only
with open("scalar_time.gob", "rb") as f:
    dec = Decoder(f)
    dec.register_codec("Time", decode_time)
    t = dec.decode()
```

A codec has a kind, `marshaler_type`, as a `Marshaler` field does: `"gob"`
(the default), `"binary"` or `"text"`. It names the Go method that writes the
bytes, so it must match the Go type, on both sides. The encoder writes values
with the codec's kind, and the decoder applies a codec only to values of its
kind; a value of another kind stays a `GobEncoded`. So a codec for a
`BinaryMarshaler`, such as `uuid.UUID`, needs `marshaler_type="binary"`:
left at the default, it decodes none of the type's values. `register_codec`
takes the same argument on `Decoder` and on `Encoder`:

```python
import io
import uuid
import pygob
from pygob import Decoder, GobEncoded
from pygob.codecs import UUIDCodec

ident = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")
data = pygob.encode(GobEncoded("UUID", ident.bytes, "binary"))

dec = Decoder(io.BytesIO(data))
dec.register_codec("UUID", UUIDCodec.decode, marshaler_type="binary")
print(dec.decode())   # 6ba7b810-9dad-11d1-80b4-00c04fd430c8
```

A decode function raises an exception for bytes that are not a valid value,
which surfaces as `GobDecodeError`, naming the type and the struct field, with
the original as its `__cause__`. That holds for pygob's own exceptions too: a
codec that decodes a nested gob payload and meets its end raises
`EndOfStreamError`, which must not end the outer stream, so the reader sees a
`GobDecodeError` and can go on to the next value. For bytes that are valid but
that its Python type cannot hold, it raises `pygob.Unrepresentable` instead,
and the decoder returns the `GobEncoded`. An exception from an encode function
surfaces as `GobEncodeError`.

A complete both-sides example, bridging a Go `type Celsius float64` whose
marshaler writes eight big-endian IEEE-754 bytes:

:::examples custom-marshaler

## Named primitive types

Go's `type Status string`, `type Celsius float64` and `type Duration int64`
encode as their underlying primitive: no marshaler is involved, and nothing on
the wire tells them apart from a plain `string`, `float64` or `int64`. So the
decoder returns the plain primitive, for you to convert.

For encoding, `SemanticType` maps such a primitive to a richer Python type:
`encode` turns the Python value into the primitive for the wire, and `zero` is
the Python value that stands for Go's zero value, which the encoder omits as Go
does. Its `decode` is there for your own code to call, since the decoder has
nothing to call it on: a decoded field holds the primitive, and
`GOB_STATUS.decode(user.Status)` converts it.

```python
import enum
from dataclasses import dataclass
from pygob import SemanticType, GOB_STRING, register_semantic_type, Schema, encode, decode, gobstruct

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

UserSchema = Schema("User", Name=GOB_STRING, Status=GOB_STATUS)
data = encode({"Name": "alice", "Status": Status.active}, schema=UserSchema)

user = decode(data)
print(user.Status)                      # active: the plain string
print(GOB_STATUS.decode(user.Status))   # Status.active

# register_semantic_type lets @gobstruct resolve the annotation.
register_semantic_type(Status, GOB_STATUS)

@gobstruct("User")
@dataclass
class User:
    Name: str
    Status: Status   # resolved to GOB_STATUS

data = encode(User(Name="alice", Status=Status.active))
```

Choose `zero` with care: a value equal to it is not sent, and Go reads the
field as its zero value (`""`, `0`), so `zero` must be the Python value that
means exactly that.

:::examples semantic-type

## `time.Duration`

`time.Duration` is the named-primitive case that comes up most: a plain `int64`
of nanoseconds, with no marshaler. pygob ships `GOB_DURATION` as a built-in
`SemanticType` mapping it to `datetime.timedelta`.

To encode one, use `GOB_DURATION` in a schema, or annotate a `@gobstruct` field
with `timedelta`:

```python
from dataclasses import dataclass
from datetime import timedelta
from pygob import gobstruct, Schema, GOB_DURATION, GOB_STRING, encode

EventSchema = Schema("Event", Name=GOB_STRING, Timeout=GOB_DURATION)
data = encode({"Name": "req", "Timeout": timedelta(seconds=5)}, schema=EventSchema)

@gobstruct("Event")
@dataclass
class Event:
    Name: str
    Timeout: timedelta   # a timedelta annotation means GOB_DURATION

data = encode(Event(Name="req", Timeout=timedelta(seconds=5)))
```

Decoding, nothing on the wire marks the field as a Duration, so it arrives as a
plain `int` of nanoseconds. Convert it explicitly:

```python
from datetime import timedelta
from pygob.codecs import duration_to_timedelta, timedelta_to_duration

td = duration_to_timedelta(5_000_000_000)         # timedelta(seconds=5)
ns = timedelta_to_duration(timedelta(minutes=1))  # 60_000_000_000
```

`timedelta_to_duration`, which `GOB_DURATION` uses, is exact: integer
arithmetic, so `timedelta(seconds=1, microseconds=1)` is 1,000,001,000 ns. A
`timedelta` beyond `time.Duration`'s range, an `int64` of nanoseconds or about
292 years either way, raises `GobEncodeError`. The way back,
`duration_to_timedelta`, keeps microseconds, the most a `timedelta` holds, and
drops the nanoseconds below one, truncating toward zero as Go's
`Duration.Truncate(time.Microsecond)` does: -1,500 ns is -1 µs.
