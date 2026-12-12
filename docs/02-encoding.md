---
title: Encoding Values
---

# Encoding Values

## Scalars

Scalars encode from native Python types. The one scalar that needs a wrapper is
an unsigned integer: Python's `int` cannot say whether a value is meant to be a
Go `int` or a Go `uint`, so `UInt` marks the unsigned ones.

:::examples encode-scalars

`UInt` subclasses `int`, so it behaves like an `int` everywhere else: arithmetic,
comparison, and use as a dict key all work unchanged.

## Three ways to describe a struct

Go structs are typed on the wire, so the encoder needs to know the type name and
the field types. pygob offers three ways to supply that, all producing identical
bytes.

### 1. Schema + plain dict

Best for one-off encoding without defining a class.

:::examples encode-struct

A `Schema` is just a name plus ordered field types. Field order matters: it
determines the field numbers used on the wire.

```python
from pygob import Schema, GOB_STRING, GOB_INT, GOB_FLOAT, GOB_BOOL

PersonSchema = Schema(
    "Person",
    Name=GOB_STRING,
    Age=GOB_INT,
    Score=GOB_FLOAT,
    Active=GOB_BOOL,
)
```

### 2. `@gobstruct` dataclass

Attach a gob type name to a dataclass and pygob derives the schema from the type
annotations.

:::examples schema-type-inference

Nested struct annotations resolve automatically, so a field annotated with
another `@gobstruct` class needs no extra configuration:

```python
from dataclasses import dataclass
from pygob import gobstruct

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
```

To put an `@gobstruct` instance in an interface field, register the name the Go
side registered its type under; see [Interface Values](06-interfaces.md#gobstruct-classes-in-interfaces).

### 3. Re-encoding a decoded `GobStruct`

A `GobStruct` carries its schema internally, so a value decoded from a Go-produced
stream can be re-encoded with no additional setup. That includes its interface
fields when they hold structs, which keep their Go names; an interface field
holding any other value comes back as the plain value, and needs a
[`GobInterface`](06-interfaces.md#any-other-value-gobinterface) to be
re-encoded, unless the stream was decoded with
[`wrap_interfaces=True`](06-interfaces.md#keeping-every-go-name-wrap_interfaces).

```python
from pygob import Decoder, Encoder
import io

with open("struct_simple.gob", "rb") as f:
    decoded = Decoder(f).decode()   # GobStruct

buf = io.BytesIO()
Encoder(buf).encode(decoded)        # no schema argument needed
```

## Recursive types

A type that refers to itself, such as a linked list or a tree, needs a schema
that contains itself. Build the schema first, then add the field that points
back to it:

```python
from pygob import GobStruct, Schema, SliceOf, GOB_INT, GOB_STRING, encode, decode

# Go: type Node struct { V int; Next *Node }
NodeSchema = Schema("Node", V=GOB_INT)
NodeSchema.fields["Next"] = NodeSchema

# Go: type Tree struct { Name string; Kids []Tree }
TreeSchema = Schema("Tree", Name=GOB_STRING)
TreeSchema.fields["Kids"] = SliceOf(TreeSchema)

tail = GobStruct("Node", NodeSchema, V=2, Next=None)
data = encode(GobStruct("Node", NodeSchema, V=1, Next=tail))
print(decode(data).Next.V)   # 2
```

Two types that refer to each other work the same way: create both schemas, then
fill in the fields that close the loop. Go pointers are transparent on the wire,
so `Next *Node` is described by `NodeSchema` itself, and a `None` field is a nil
pointer. As in Go, the encoder gives a struct type its ID before its fields'
types, so the definition can name its own ID. A linked list or tree decoded from
Go carries such a schema already, and re-encodes as it is.

A collection can contain itself with no struct in between: Go's `type S []S`,
`type M map[string]M` or `type A [2][]A`. A collection descriptor cannot be
filled in after it is made, so give it its element as a callable of no
arguments instead, which it calls the first time the element is needed:

```python
from pygob import ArrayOf, MapOf, Schema, SliceOf, GOB_STRING, encode, decode

S: SliceOf = SliceOf(lambda: S)              # Go: type S []S
M: MapOf = MapOf(GOB_STRING, lambda: M)      # Go: type M map[string]M
A: ArrayOf = ArrayOf(lambda: SliceOf(A), 2)  # Go: type A [2][]A

# Go: type Cycles struct { S S; M M; A A }
CyclesSchema = Schema("Cycles", S=S, M=M, A=A)
data = encode({"S": [[], [[]]], "M": {"a": {}}, "A": [[], []]}, schema=CyclesSchema)
print(decode(data).S)                  # [[], [[]]]

print(decode(encode([[], [[]]], elem_type=S)))   # a top-level S: [[], [[]]]
```

`SliceOf` and `ArrayOf` take the callable for their element, and `MapOf` for its
values; a map key cannot be a slice or a map in Go. The annotations are for type
checkers, which cannot infer the type of a name used in its own definition.
Such a collection gets its
type ID when the encoder comes back to it while describing its element, as in
Go, and two descriptors built this way are equal when they describe the same
type. A collection like these decoded from Go carries such a descriptor already,
and re-encodes as it is.

## Zero-valued fields are omitted

Gob transmits struct fields as delta-encoded (field number, value) pairs, and
skips any field holding its type's zero value. This is a wire-format property,
not a pygob optimisation; the decoder fills the field back in.

:::examples zero-fields-omitted

The practical consequence is that a struct where every field is zero encodes to
just its type definition and a terminator. It also means byte-length is not a
reliable proxy for "did my data get encoded".
