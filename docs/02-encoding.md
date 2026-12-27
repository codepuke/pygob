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

## What each field takes

Every value is checked against the Go kind of the field, element or map entry
it goes in. A slot takes the Python types the decoder produces for that kind,
plus a few conversions, range-checked:

| Go kind | Takes |
|---|---|
| `bool` | `bool` only |
| `int` (int64) | `int`, not `bool` (an `IntEnum` or `UInt` is fine), from -2**63 to 2**63-1 |
| `uint` (uint64) | `int`, not `bool`, from 0 to 2**64-1 |
| `float64` | `float`, or `int` (not `bool`) that a float can hold |
| `complex128` | `complex`, `float` or `int` (not `bool`) |
| `string` | `str` |
| `[]byte` | `bytes`, `bytearray` or `memoryview` |
| slice or array | `list` or `tuple`; an array of exactly its length |
| map | `dict`, or any other mapping |
| struct | `dict`, `GobStruct`, `FrozenGobStruct` or `@gobstruct` instance |

Anything else is a `GobEncodeError` that names where the value is, the Go kind
and the Python type, such as `Outer.Items[1].Y: Go int (int64) takes a Python
int, got 'str'`. Python's `bool` is an `int`, but it is not taken for one (nor
an `int` for a `bool`): the decoder never produces either, so it is almost
always a mistake, as in `[True, 2]`. A struct's `dict` or `GobStruct` may hold
only fields of its schema, so a misspelt key is an error rather than a field
silently dropped, and a struct that carries its own schema, a `GobStruct` or
an `@gobstruct` instance, must be of the field's type: its schema must produce
the same definition as the field's (see
[Types that share a name](#types-that-share-a-name)). An exception raised by
your own code while encoding (a `SemanticType`'s converter, a codec) surfaces
as `GobEncodeError` too, with the original as its `__cause__`.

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

## Types that share a name

Go names a struct type on the wire by its bare name, so `api.User` and
`db.User`, or two function-local `Point` types, all travel as `User` or
`Point`. The encoder gives two struct schemas one type ID exactly when they
produce the same definition: the same name, the same field names in the same
order, and the same field types. So schemas of different types never share an
ID, whatever their names, and a decoded `a.Point` and `b.Point` re-encode as
the two types they are:

```python
import io
from pygob import Decoder, Encoder, Schema, GOB_INT, GOB_STRING

APoint = Schema("Point", X=GOB_INT)        # Go: package a's Point
BPoint = Schema("Point", Name=GOB_STRING)  # Go: package b's Point
Pair = Schema("Pair", A=APoint, B=BPoint)

buf = io.BytesIO()
Encoder(buf).encode({"A": {"X": 7}, "B": {"Name": "seven"}}, schema=Pair)
buf.seek(0)
print(Decoder(buf).decode())   # GobStruct('Pair', A=GobStruct('Point', X=7), B=GobStruct('Point', Name='seven'))
```

The other way round, two schema objects that describe one type, built by a
helper on each call or decoded next to your own, share one ID, as Go requires
when one field's type reaches the type twice (a `map[Point]Point`). Field types
compare by what goes on the wire: `GOB_DURATION` is the `GOB_INT` it is sent
as, and a collection's element given as a callable is compared by what it
returns. Go accepts one ID for two types of one definition, such as `a.Point`
and `b.Point` with the same fields, so this is safe however many packages share
the name.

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

Build each such collection once and use that one descriptor wherever the type
appears. The encoder identifies a collection that contains itself by the
descriptor object, so two separately built descriptors of one Go type, say two
`A`s used side by side in one struct, get two type IDs, and Go refuses a field
whose type reaches `A` through both. (Struct schemas have no such limit: two
equal schemas share one ID, however they were built.)

## Nesting depth

`Encoder` and `encode()` refuse a value that nests deeper than `max_depth`
levels, 10,000 by default, the decoder's limit. Each struct, slice, array, map
and interface value is a level, as the decoder counts them, so a value that
encodes with a given `max_depth` decodes with it, and one that would not decode
is not written:

```python
import pygob
from pygob import GobEncodeError, SliceOf

S: SliceOf = SliceOf(lambda: S)   # Go: type S []S
try:
    pygob.encode([[[]]], elem_type=S, max_depth=2)
except GobEncodeError as e:
    print(e)   # [0][0]: value nests deeper than max_depth (2)
```

Python's recursion limit binds first at the defaults: each level costs the
encoder about three stack frames, so at the default limit of 1,000 frames it
stops roughly 300 levels down (an interface holding a struct is two levels).
That too is a `GobEncodeError`, never a `RecursionError`, and the encoder can
still be used afterwards. Go encodes a 2,000-node linked list without trouble,
so to encode one that deep, raise `sys.setrecursionlimit` as well.

## Zero-valued fields are omitted

Gob transmits struct fields as delta-encoded (field number, value) pairs, and
skips any field holding its type's zero value. This is a wire-format property,
not a pygob optimisation; the decoder fills the field back in.

:::examples zero-fields-omitted

The practical consequence is that a struct where every field is zero encodes to
just its type definition and a terminator. It also means byte-length is not a
reliable proxy for "did my data get encoded".

What counts as zero depends on the field's kind, as in Go's encoder:

| Field | Left out when it is |
|---|---|
| a number, `bool`, string or `bytes` | zero, `False`, `""` or empty |
| a slice (`SliceOf`) | `None`, or an empty `list` or `tuple`, as Go leaves out a nil or empty slice |
| a map (`MapOf`) | `None` only: Go sends an empty map, so the receiver can write to it |
| an array (`ArrayOf`) or a struct | `None` only, a nil pointer: Go sends every array and struct, zeros included |
| an interface | `None`, a nil interface |
| a marshaler (`Marshaler`) | `None` |

The decoder fills absent fields back in: an absent slice is `[]`, an absent
map `{}`, and an absent array, struct, interface or marshaler `None`.

A marshaler field, such as a `time.Time`, is the one kind where Go and pygob
differ. Go leaves one out when it holds the type's zero value (`IsZero()`) and
when it is a nil pointer, alike, so an absent one decodes to `None`, codecs or
not, and `None` re-encodes as absent, which Go reads back as it was. pygob
cannot ask a marshaler value whether it is zero, so a zero time you set
yourself is sent; Go reads it as the zero time, the same value, so that is
harmless.
