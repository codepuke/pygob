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

## Python → Go: register the concrete type

Encoding is the direction that needs help, because pygob has to write a Go type
name it cannot otherwise know. Register it against the concrete type's schema,
using the fully-qualified Go name (`main.Point`, not `Point`).

:::examples interface-values

Use `GOB_INTERFACE` as the field type in the containing schema, or as the
element type of a slice or map (`SliceOf(GOB_INTERFACE)`,
`MapOf(GOB_STRING, GOB_INTERFACE)`). A concrete value may itself hold interface
fields; pygob sends each concrete type's definition once, as a message of its
own ahead of the value that first uses it, so interfaces nest to any depth and
Go decodes the result. The concrete value must be a struct: a `GobStruct` or
an `@gobstruct` instance.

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
