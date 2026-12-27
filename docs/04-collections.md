---
title: Collections
---

# Collections

## Slices

A Python `list` encodes as a Go slice. The element type is inferred from the
values.

:::examples encode-slice

## Maps

A Python `dict` encodes as a Go map, with both key and element types inferred.

:::examples encode-map

Go map iteration order is unspecified, so two encodings of the same map may
differ byte-for-byte while both being correct. Compare decoded values, never
bytes, when maps are involved.

### Struct, array and marshaler keys

Go allows a struct or an array as a map key (`map[Point]int`,
`map[[2]int]string`), but a Python `dict` key must be hashable. So a key
decodes in hashable form: a struct as a `FrozenGobStruct`, an array as a
`tuple`, at any depth and inside an `interface{}` key too, and a marshaler such
as `uuid.UUID` as a `GobEncoded` (or its codec's value, such as `uuid.UUID`).

`FrozenGobStruct` reads like a `GobStruct` and equals one with the same type
name and fields, as a `frozenset` equals a `set`, but it cannot be changed. Its
hash ignores field order. The encoder takes either, and takes a `tuple` as an
array, so a decoded map re-encodes as it is:

```python
import pygob
from pygob import FrozenGobStruct, Schema, GOB_INT

PointSchema = Schema("Point", X=GOB_INT, Y=GOB_INT)
data = pygob.encode({FrozenGobStruct("Point", PointSchema, X=3, Y=4): "here"})

places = pygob.decode(data)
key = next(iter(places))
print(key)   # FrozenGobStruct('Point', X=3, Y=4)
print(places[FrozenGobStruct(key.gob_type, key.gob_schema, X=3, Y=4)])   # here

print(pygob.decode(pygob.encode({(1, 2): "a"})))   # {(1, 2): 'a'}
```

Build a lookup key from the decoded key's `gob_type`, as above, rather than
from the Go type name: Go sends a struct type that it first reached as a map
key or element with an empty name, so `gob_type` may be `""`. A key taken from
iterating over the map always works.

A key struct holds a slice or a map only through a pointer (`*[]int`,
`*map[string]int`), since Go cannot compare slices or maps, and gob sends what
the pointer holds. In a key, such a slice decodes to a `tuple` and such a map
to a `FrozenMap`: an immutable, hashable mapping that reads like a `dict` and
equals any mapping with the same items. The encoder takes both back in a
`SliceOf` or `MapOf` field, so the key re-encodes. A field that was not sent is
a nil pointer, so it decodes to `None` in a key, where the same field in any
other struct decodes to `[]` or `{}`.

Go compares those pointers, and Python compares what they hold, so two Go keys
whose pointers differ but point at equal slices are one key in Python. Such a
map is a `GobDecodeError`, as any map whose distinct Go keys would collapse is
(see [Type Mapping & Limitations](08-type-mapping.md#limitations)).

## Arrays

Gob distinguishes a fixed-size array from a slice. Pass `array_length` to encode
a list as an array.

:::examples encode-array

A Go `[3]int` decodes to an ordinary 3-element Python `list`. Where the array
sits in a struct, the struct's decoded schema keeps its type, `ArrayOf(GOB_INT,
3)`, so the struct re-encodes with the array as it came. An array map key
decodes to a `tuple`, which encodes as an array of its length. Only a top-level
array comes back as a bare `list`, which encodes as a slice unless
`array_length` is given.

Go sends an array field whatever it holds, all zeros included. The one way an
array field goes unsent is a nil pointer to one (a `*[3]int` field), so an
absent array field decodes to `None`, as an absent struct field does, and
`None` encodes as that nil pointer again. An array that is there must have
exactly its type's length, wherever it appears: a field, an element, a map key
or value, the top level, an interface value. Any other length, `[]` for a
`[3]int` included, raises `GobEncodeError` naming both counts.

## Empty collections

An empty list or dict carries no values to infer element types from, so the types
must be stated explicitly.

:::examples empty-collections

## Structs inside collections

A dict is ambiguous (it could be a map or a struct), so a collection of structs
needs `elem_type` naming the struct's schema.

:::examples slice-of-structs

The same applies to maps with struct values:

```python
from pygob import encode, Schema, GOB_INT

PointSchema = Schema("Point", X=GOB_INT, Y=GOB_INT)
data = encode({"origin": {"X": 0, "Y": 0}}, elem_type=PointSchema)
```

## Structs inside structs

A struct field whose type is another struct takes that struct's `Schema` as its
field type.

:::examples nested-struct

## Collection fields in a schema

When a struct field is itself a collection, describe it with `SliceOf`, `MapOf`,
or `ArrayOf`:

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

Every descriptor a schema field takes (a `GOB_*` constant, a `Schema`,
`SliceOf`, `MapOf`, `ArrayOf`, `Marshaler` or `SemanticType`) is a
`pygob.FieldType`, the type to annotate your own code with. A collection that
contains itself, such as Go's `type S []S`, takes its element as a callable:
`S: SliceOf = SliceOf(lambda: S)` (see
[Recursive types](02-encoding.md#recursive-types)).

With `@gobstruct`, the equivalent annotations are inferred:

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
