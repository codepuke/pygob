---
title: Interface Values
---

# Interface Values

A Go `interface{}` field transmits the concrete type's name alongside the value.
The two directions have different requirements.

## Go → Python: nothing to configure

Decoding needs no registration. The stream embeds the concrete type's definition
inline, so the decoder resolves it on the fly and returns the inner value —
a `GobStruct` with `.gob_type` set, when the concrete value is a struct.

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

print(result.Value.X)   # 10 — concrete type decoded automatically
```

The decoded value does not keep the Go name its type had in the stream: an
`int` from an interface is a plain `int`. To encode it into an interface
again, give the name back, as the next sections show.

## Python → Go: name the concrete type

Encoding is the direction that needs help, because pygob has to write a Go type
name it cannot otherwise know. For a struct, register the name against the
concrete type's schema, using the fully-qualified Go name (`main.Point`, not
`Point`).

:::examples interface-values

Use `GOB_INTERFACE` as the field type in the containing schema, or as the
element type of a slice or map (`SliceOf(GOB_INTERFACE)`,
`MapOf(GOB_STRING, GOB_INTERFACE)`). A concrete value may itself hold interface
fields; pygob sends each concrete type's definition once, as a message of its
own ahead of the value that first uses it, so interfaces nest to any depth and
Go decodes the result. A registered struct goes in as a `GobStruct` or an
`@gobstruct` instance; any other value goes in as a `GobInterface`.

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
`GobInterface` elements.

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
wherever an interface appears: a struct field, a slice element, or a map key.
Go's `map[any]int{nil: 1, "a": 2}` decodes to `{None: 1, 'a': 2}`. To encode
such a map, wrap the keys that are not nil, and pass `key_type=GOB_INTERFACE`,
since `None` alone does not say what the key type is:

```python
import pygob
from pygob import GobInterface, GOB_INTERFACE, GOB_STRING

data = pygob.encode({None: 1, GobInterface("string", GOB_STRING, "a"): 2}, key_type=GOB_INTERFACE)
print(pygob.decode(data))   # {None: 1, 'a': 2}
```

## Top-level interface values

Go's `enc.Encode(&x)`, with `x` of type `any`, writes a top-level interface
value: the type name travels with it, and the reader decodes it with
`var x any; dec.Decode(&x)`. Encode a `GobInterface` at the top level to write
one:

```python
import pygob
from pygob import GobInterface, GOB_INT

data = pygob.encode(GobInterface("int", GOB_INT, 42))
print(pygob.decode(data))   # 42
```

## `@gobstruct` classes register themselves

A class decorated with `@gobstruct` is added to the registry at decoration time,
so no explicit `register()` call is needed:

```python
from dataclasses import dataclass
from pygob import gobstruct, Encoder, Schema, GOB_STRING, GOB_INTERFACE
import io

@gobstruct("Point")   # auto-registered
@dataclass
class Point:
    X: int
    Y: int

ContainerSchema = Schema("Container", Name=GOB_STRING, Value=GOB_INTERFACE)

buf = io.BytesIO()
enc = Encoder(buf)
enc.encode({"Name": "box", "Value": Point(X=10, Y=20)}, schema=ContainerSchema)
```

Encoding an interface field holding a struct with no registration and no
`@gobstruct` decoration raises `GobEncodeError`.
