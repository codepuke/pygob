---
title: Interface Values
---

# Interface Values

A Go `interface{}` field transmits the concrete type's name alongside the value.
The two directions have different requirements.

## Go → Python: nothing to configure

Decoding needs no registration. The stream embeds the concrete type's definition
inline, so the decoder resolves it on the fly and returns the inner value: a
`GobStruct` with `.gob_type` set, when the concrete value is a struct.

That holds at any depth: an interface whose value is a struct holding another
interface, slices and maps of interfaces, and a top-level interface (Go's
`enc.Encode(&x)` with `x` an `interface{}`) all decode the same way. The first
time a concrete type appears, Go sends its definition partway through the
value, which can split the value across messages or into chunks; the decoder
reads straight through, as `encoding/gob` does.

```python
from pygob import Decoder

with open("container.gob", "rb") as f:
    result = Decoder(f).decode()

print(result.Value.X)        # 10: the concrete type is decoded automatically
print(result.Value.go_name)  # main.Point
```

A struct that came out of an interface keeps the name its Go type was
registered under, which the stream sends with it, as `go_name`: `main.Point`
for Go's `gob.Register(Point{})` in package `main`, or `*main.Point` for
`gob.Register(&Point{})`. So it goes back into an interface under the same
name, and a decoded struct with interface fields re-encodes as it came. By
default any other value comes back plain: an `int` from an interface is a
plain `int`, so encoding it into an interface again needs its name back, as
the sections below show, unless you decode with `wrap_interfaces=True`, which
keeps every name. `go_name` takes no part in equality, and is `None` on a
struct that did not come from an interface.

## Keeping every Go name: `wrap_interfaces`

Pass `wrap_interfaces=True` to `Decoder` or `decode()`, and every interface
value that is not nil decodes to a [`GobInterface`](#any-other-value-gobinterface)
instead: the name the stream sent with it, the field type descriptor of its
concrete type, and the value, decoded as it would be otherwise. That holds in
a struct field, a slice element, a map key or value, at any depth, and for a
top-level interface value, which itself comes back as a `GobInterface`. A
struct inside one keeps its `go_name` too, and the wrapper's type is the
struct's own schema.

```python
import io
import pygob
from pygob import Decoder, Encoder, GobInterface, Schema, GOB_FLOAT, GOB_INTERFACE, GOB_STRING

# Go: Container{Name: "temp", Value: Celsius(21.5)}, with type Celsius float64
# and gob.Register(Celsius(0)).
ContainerSchema = Schema("Container", Name=GOB_STRING, Value=GOB_INTERFACE)
data = pygob.encode({"Name": "temp", "Value": GobInterface("main.Celsius", GOB_FLOAT, 21.5)},
                    schema=ContainerSchema)

print(pygob.decode(data).Value)                        # 21.5
box = pygob.decode(data, wrap_interfaces=True)
print(box.Value)                                       # GobInterface('main.Celsius', 4, 21.5)
assert pygob.decode(pygob.encode(box), wrap_interfaces=True) == box   # as it came
```

A re-encoded wrapper writes the same name and an equivalent type definition,
so Go decodes it to the type it sent: `main.Celsius` above, not `float64`. Go
map keys that differ in Go but are equal in Python, such as `int(1)`,
`int64(1)`, `true` and `1.0` in a `map[any]int`, stay apart as wrapped keys,
since their names differ; unwrapped, they would be one key, so such a map is a
`GobDecodeError` that points here (see
[Type Mapping & Limitations](08-type-mapping.md#limitations)).

A value a codec decoded re-encodes only through the same codec: with
`DEFAULT_CODECS`, a `time.Time` in an interface comes back as
`GobInterface("time.Time", Marshaler("Time", "gob"), datetime(...))`, and the
encoder needs the codec to write it. Decode without codecs to keep the bytes
as a `GobEncoded`, which round-trips exactly.

The option is off by default, so that a plain value stays plain.

## Python → Go: name the concrete type

Encoding is the direction that needs help, because pygob has to write a Go
type name it cannot otherwise know. The name must be the one the Go reader
registered the type under. `gob.Register(Point{})` in package `main`
registers `main.Point`, not `Point`; `gob.Register(&Point{})` registers
`*main.Point`; `gob.RegisterName` registers whatever name it is given. For a
struct, register that name against its schema:

:::examples interface-values

Use `GOB_INTERFACE` as the field type in the containing schema, or as the
element type of a slice or map (`SliceOf(GOB_INTERFACE)`,
`MapOf(GOB_STRING, GOB_INTERFACE)`). A concrete value may itself hold interface
fields; pygob sends each concrete type's definition once, as a message of its
own ahead of the value that first uses it, so interfaces nest to any depth and
Go decodes the result.

A struct goes in as a `GobStruct`, a `FrozenGobStruct` or an `@gobstruct`
instance, under the first name it has of:

1. its `go_name`, which a struct decoded from an interface carries (and which
   a `GobStruct` can be given: `point.go_name = "main.Point"`);
2. the name `Encoder.register` gave its schema's type: a schema that produces
   the same definition, the same name and the same fields in the same order,
   so `register("a.Point", APoint)` and `register("b.Point", BPoint)` both
   hold for two types named `Point`;
3. its schema's bare name, such as `Point`, which Go accepts only if it
   registered the type with `gob.RegisterName("Point", Point{})`.

A struct with no name at all raises `GobEncodeError`. Any other value goes in
as a `GobInterface`.

## Any other value: `GobInterface`

Go puts values of every type in interfaces, not only structs. A Python value
does not say which Go type it is (an `int` could be Go's `int`, `int64` or
`time.Duration`), so wrap it in `GobInterface(go_name, wire_type, value)`:

```python
import io
from pygob import (
    Decoder, Encoder, GobInterface, MapOf, Schema, SliceOf,
    GOB_FLOAT, GOB_INT, GOB_INTERFACE, GOB_STRING,
)

# Go: type Container struct { Name string; Value any }
ContainerSchema = Schema("Container", Name=GOB_STRING, Value=GOB_INTERFACE)

buf = io.BytesIO()
enc = Encoder(buf)
enc.encode({"Name": "count", "Value": GobInterface("int", GOB_INT, 3)}, schema=ContainerSchema)
enc.encode({"Name": "ratio", "Value": GobInterface("float64", GOB_FLOAT, 0.5)}, schema=ContainerSchema)
enc.encode({"Name": "tags", "Value": GobInterface("[]string", SliceOf(GOB_STRING), ["a", "b"])},
           schema=ContainerSchema)
enc.encode({"Name": "counts", "Value": GobInterface("map[string]int", MapOf(GOB_STRING, GOB_INT), {"a": 1})},
           schema=ContainerSchema)

buf.seek(0)
dec = Decoder(buf)
print([dec.decode().Value for _ in range(4)])   # [3, 0.5, ['a', 'b'], {'a': 1}]
```

`go_name` is the name Go knows the type by. For a type without a name of its
own that is `reflect.Type.String()`: `int`, `string`, `float64`, `bool`,
`[]int`, `[]string`, `[]uint8` for `[]byte`, `map[string]int`,
`[]interface {}`. For a named type it is the name passed to `gob.Register`,
such as `main.Point`. `wire_type` is a field type descriptor, as in a `Schema`
(`GOB_INT`, `SliceOf(GOB_STRING)`, a `Schema` for a struct); it cannot be
`GOB_INTERFACE`, since an interface always holds a value of a concrete type.
The value may hold further interfaces, such as a `[]interface {}` of
`GobInterface` elements. Go's decoder refuses a name longer than 1,024 bytes of
UTF-8, and pygob's reads a name as strict UTF-8, so the encoder raises
`GobEncodeError` for a longer name, or one holding a lone surrogate (such as a
byte `string_errors="surrogateescape"` escaped, which a string value may
carry), rather than write it, whether it comes from a `GobInterface`, a
struct's `go_name` or `register`.

On the Go side, every type that arrives in an interface must be registered
with `gob.Register`, except the ones Go registers itself: the basic types
(`int`, `string`, `float64`, ...) and slices of them. Maps are not among them,
so a Go program reading the `map[string]int` above needs:

```go
gob.Register(map[string]int{})
```

A value in an interface that is neither a `GobInterface` nor a struct raises
`GobEncodeError`.

## Nil interfaces

A nil interface decodes as `None`, and `None` encodes as a nil interface,
wherever an interface appears: a struct field, a slice element, a map key or
value, and the top level. Go's `map[any]int{nil: 1, "a": 2}` decodes to
`{None: 1, 'a': 2}`. To encode such a map, wrap the keys that are not nil. A
`None` can only be a nil interface, so a top-level list whose elements, or a
dict whose keys or values, include a `None` or a `GobInterface` is a
collection of interfaces, whichever comes first; a value that decoded with
`wrap_interfaces=True`, such as Go's `[]any{nil, 1}`, re-encodes as it came:

```python
import pygob
from pygob import GobInterface, GOB_STRING

data = pygob.encode({None: 1, GobInterface("string", GOB_STRING, "a"): 2})
print(pygob.decode(data))   # {None: 1, 'a': 2}
```

A bare value among them, such as the `1` in `[None, 1]`, still needs its Go
type's name, and raises `GobEncodeError` until it is wrapped. Pass
`key_type=GOB_INTERFACE` or `elem_type=GOB_INTERFACE` to say so outright.

## Top-level interface values

Go's `enc.Encode(&x)`, with `x` of type `any`, writes a top-level interface
value: the type name travels with it, and the reader decodes it with
`var x any; dec.Decode(&x)`. It decodes to the value it holds, or, with
`wrap_interfaces=True`, to a `GobInterface`, which is the only way a struct
from one goes back as an interface value rather than as a plain struct. Encode
a `GobInterface` at the top level to write one, or `None` for a nil one, which
Go's `Encode(&x)` writes for a nil `x` (`03 10 00 00`):

```python
import pygob
from pygob import GobInterface, GOB_INT

data = pygob.encode(GobInterface("int", GOB_INT, 42))
print(pygob.decode(data))   # 42
print(pygob.encode(None).hex())   # 03100000
```

## `@gobstruct` classes in interfaces

A class decorated with `@gobstruct("Point")` has a schema named `Point`, the
bare name. Unless the Go reader registered the type under that name, register
the name it did use, against the class's schema, which `schema_of` returns
(typed, unlike the `__gob_schema__` attribute where `@gobstruct` keeps it):

```python
import io
from dataclasses import dataclass
from pygob import Decoder, Encoder, Schema, gobstruct, schema_of, GOB_INTERFACE, GOB_STRING

@gobstruct("Point")
@dataclass
class Point:
    X: int
    Y: int

ContainerSchema = Schema("Container", Name=GOB_STRING, Value=GOB_INTERFACE)

buf = io.BytesIO()
enc = Encoder(buf)
enc.register("main.Point", schema_of(Point))   # Go: gob.Register(Point{})
enc.encode({"Name": "box", "Value": Point(X=10, Y=20)}, schema=ContainerSchema)

buf.seek(0)
print(Decoder(buf).decode().Value.go_name)   # main.Point
```
