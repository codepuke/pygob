"""Public type system: GobStruct, UInt, Schema, GobEncoded, SemanticType, and the @gobstruct decorator."""

from __future__ import annotations

import dataclasses
import reprlib
from collections.abc import ItemsView, Iterable, Iterator, KeysView, Mapping, ValuesView
from typing import Any, Callable, Protocol, TypeAlias, TypeVar, get_args, get_origin

from datetime import timedelta as _timedelta

from pygob.wire import BOOL, INT, UINT, FLOAT, BYTES, STRING, COMPLEX, INTERFACE

# Re-export as GOB_* constants for public API convenience
GOB_BOOL = BOOL
GOB_INT = INT
GOB_UINT = UINT
GOB_FLOAT = FLOAT
GOB_BYTES = BYTES
GOB_STRING = STRING
GOB_COMPLEX = COMPLEX
GOB_INTERFACE = INTERFACE


class UInt(int):
    """Marker for unsigned int encoding. Subclasses int so it works everywhere."""
    pass


# ---------------------------------------------------------------------------
# SemanticType — Python-side conversion over a primitive wire type
# ---------------------------------------------------------------------------


class SemanticType:
    """Schema field descriptor for Go named primitive types.

    Use this when a Go type is defined as a named alias over a primitive
    (e.g. ``type Duration int64``, ``type Status string``) and you want the
    Python side to use a richer type with automatic conversion.

    The *wire_type* must be a bootstrap type ID (``GOB_INT``, ``GOB_STRING``,
    ``GOB_FLOAT``, etc.) — the primitive that gob actually encodes on the wire.
    The *encode* and *decode* callables convert between the Python type and the
    wire-compatible primitive.  *zero* is the Python zero value for omit-zero
    detection.  *python_type*, if provided, is used by the ``@gobstruct``
    decorator to infer this descriptor from a type annotation.

    Example — a Go ``type Celsius float64`` field kept as a plain float::

        GOB_CELSIUS = SemanticType(
            wire_type=GOB_FLOAT,
            encode=float,
            decode=float,
            zero=0.0,
            python_type=float,  # omit if not needed in @gobstruct
        )

    Example — a Go ``type Status string`` mapped to a Python enum.  *zero*
    must be the member that stands for Go's zero value, ``""``, since a value
    equal to it is not sent::

        class Status(enum.Enum):
            unset = ""          # Go's zero value for a string type
            active = "active"
            inactive = "inactive"

        GOB_STATUS = SemanticType(
            wire_type=GOB_STRING,
            python_type=Status,
            encode=lambda s: s.value,
            decode=Status,
            zero=Status.unset,
        )

        MySchema = Schema("User", Name=GOB_STRING, Status=GOB_STATUS)

    To use a custom ``SemanticType`` with ``@gobstruct`` annotations, register
    it with :func:`register_semantic_type`.
    """

    def __init__(
        self,
        *,
        wire_type: int,
        encode: Callable[[Any], Any],
        decode: Callable[[Any], Any],
        zero: Any,
        python_type: type | None = None,
    ) -> None:
        self.wire_type = wire_type
        self.encode = encode
        self.decode = decode
        self.zero = zero
        self.python_type = python_type

    def __repr__(self) -> str:
        return (
            f"SemanticType(wire_type={self.wire_type!r}, python_type={self.python_type!r})"
        )

    def __eq__(self, other: object) -> bool:
        return self is other  # identity comparison — each SemanticType is a singleton

    def __hash__(self) -> int:
        return id(self)


def register_semantic_type(python_type: type, semantic: SemanticType) -> None:
    """Register a :class:`SemanticType` for use in ``@gobstruct`` annotations.

    After registration, ``@gobstruct`` will automatically map fields annotated
    with *python_type* to *semantic* when building the schema.

    Args:
        python_type: The Python annotation type to map (e.g. a custom class).
        semantic: The :class:`SemanticType` descriptor to use for that annotation.

    Example, with the ``Status`` enum of :class:`SemanticType`'s example::

        class Status(enum.Enum):
            unset = ""
            active = "active"

        GOB_STATUS = SemanticType(
            wire_type=GOB_STRING, python_type=Status,
            encode=lambda s: s.value, decode=Status, zero=Status.unset,
        )
        register_semantic_type(Status, GOB_STATUS)

        @gobstruct("User")
        @dataclass
        class User:
            Name: str
            Status: Status   # resolved to GOB_STATUS automatically
    """
    _PYTHON_TO_GOB[python_type] = semantic


# ---------------------------------------------------------------------------
# Collection type descriptors — used in Schema field definitions
# ---------------------------------------------------------------------------


def _lazy_descriptor(owner: str, desc: FieldType | Callable[[], FieldType]) -> FieldType | Callable[[], FieldType]:
    """Check what a collection descriptor was given for its element.

    A field type descriptor is taken as it is; any other callable is kept, to
    be called once, when the element is first needed.  A class is neither: it
    is callable, but calling it makes no descriptor.
    """
    if isinstance(desc, type):
        raise TypeError(
            f"{owner} takes a field type descriptor (GOB_INT, a Schema, SliceOf(...), ...) "
            f"or a callable that returns one, such as lambda: S; got the class {desc.__name__}"
        )
    return desc


def _resolve(owner: str, thunk: Callable[[], FieldType]) -> FieldType:
    """Call the callable a collection descriptor was given for its element."""
    desc = thunk()
    if callable(desc):
        raise TypeError(
            f"the callable given to {owner} must return a field type descriptor, "
            f"got {desc!r}"
        )
    return desc


class SliceOf:
    """Field type descriptor for a Go slice type.

    Use as a Schema field type to describe a ``[]T`` Go field::

        Schema("Foo", Items=SliceOf(GOB_INT), Names=SliceOf(GOB_STRING))

    *elem_type* may be a bootstrap type ID (``GOB_INT`` etc.), a ``Schema``
    for struct-typed elements, or another collection descriptor for nested
    collections.  It may also be a callable of no arguments that returns one,
    called once, the first time ``elem_type`` is read.  That is how a slice
    refers to itself, as Go's ``type S []S`` does (the annotation is for type
    checkers)::

        S: SliceOf = SliceOf(lambda: S)
    """

    def __init__(self, elem_type: FieldType | Callable[[], FieldType]) -> None:
        self._elem_type = _lazy_descriptor("SliceOf", elem_type)

    @property
    def elem_type(self) -> FieldType:
        """The element type's descriptor; a callable given for it is called now, once."""
        elem = self._elem_type
        if callable(elem):
            elem = self._elem_type = _resolve("SliceOf", elem)
        return elem

    @elem_type.setter
    def elem_type(self, elem_type: FieldType | Callable[[], FieldType]) -> None:
        self._elem_type = _lazy_descriptor("SliceOf", elem_type)

    # A self-referential slice (``type S []S``) prints as ``SliceOf(...)``.
    @reprlib.recursive_repr()
    def __repr__(self) -> str:
        return f"SliceOf({self.elem_type!r})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SliceOf):
            return NotImplemented
        return _desc_eq(self, other, set())

    def __hash__(self) -> int:
        return hash(_hashable(self))


class MapOf:
    """Field type descriptor for a Go map type.

    Use as a Schema field type to describe a ``map[K]V`` Go field::

        Schema("Foo", Counts=MapOf(GOB_STRING, GOB_INT))

    *key_type* is the key type's descriptor.  *val_type* may be a bootstrap
    type ID, a ``Schema``, or another collection descriptor, or a callable of
    no arguments that returns one, called once, the first time ``val_type``
    is read.  That is how a map refers to itself, as Go's
    ``type M map[string]M`` does::

        M: MapOf = MapOf(GOB_STRING, lambda: M)

    The key takes no callable: a Go map key cannot be a slice or a map.
    """

    def __init__(self, key_type: FieldType, val_type: FieldType | Callable[[], FieldType]) -> None:
        self.key_type = key_type
        self._val_type = _lazy_descriptor("MapOf", val_type)

    @property
    def val_type(self) -> FieldType:
        """The value type's descriptor; a callable given for it is called now, once."""
        val = self._val_type
        if callable(val):
            val = self._val_type = _resolve("MapOf", val)
        return val

    @val_type.setter
    def val_type(self, val_type: FieldType | Callable[[], FieldType]) -> None:
        self._val_type = _lazy_descriptor("MapOf", val_type)

    @reprlib.recursive_repr()
    def __repr__(self) -> str:
        return f"MapOf({self.key_type!r}, {self.val_type!r})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, MapOf):
            return NotImplemented
        return _desc_eq(self, other, set())

    def __hash__(self) -> int:
        return hash(_hashable(self))


class ArrayOf:
    """Field type descriptor for a Go array type.

    Use as a Schema field type to describe a ``[N]T`` Go field::

        Schema("Foo", Coords=ArrayOf(GOB_FLOAT, 3))

    *elem_type* may be a bootstrap type ID, a ``Schema``, or another
    collection descriptor, or a callable of no arguments that returns one,
    called once, the first time ``elem_type`` is read; Go's
    ``type A [2][]A`` is ``A: ArrayOf = ArrayOf(lambda: SliceOf(A), 2)``.
    *length* is the fixed number of elements.
    """

    def __init__(self, elem_type: FieldType | Callable[[], FieldType], length: int) -> None:
        self._elem_type = _lazy_descriptor("ArrayOf", elem_type)
        self.length = length

    @property
    def elem_type(self) -> FieldType:
        """The element type's descriptor; a callable given for it is called now, once."""
        elem = self._elem_type
        if callable(elem):
            elem = self._elem_type = _resolve("ArrayOf", elem)
        return elem

    @elem_type.setter
    def elem_type(self, elem_type: FieldType | Callable[[], FieldType]) -> None:
        self._elem_type = _lazy_descriptor("ArrayOf", elem_type)

    @reprlib.recursive_repr()
    def __repr__(self) -> str:
        return f"ArrayOf({self.elem_type!r}, {self.length})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ArrayOf):
            return NotImplemented
        return _desc_eq(self, other, set())

    def __hash__(self) -> int:
        return hash(_hashable(self))


def _desc_eq(a: object, b: object, assumed: set[tuple[int, int]]) -> bool:
    """Compare two field type descriptors structurally, cycles included.

    A recursive type has a descriptor that contains itself: a schema
    (``type Node struct { Next *Node }``) or a collection (``type S []S``).
    A pair of descriptors already being compared further up is taken to be
    equal, so the comparison ends; the result is still exact, because every
    other part of the two graphs must match for it to hold.  So two
    descriptors are equal when they describe the same type, however they
    were built: ``S = SliceOf(lambda: S)`` equals ``T = SliceOf(lambda:
    SliceOf(T))``.  Field order does not count, as for a ``dict``.
    """
    if a is b:
        return True
    if not isinstance(a, (Schema, SliceOf, ArrayOf, MapOf)):
        if isinstance(b, (Schema, SliceOf, ArrayOf, MapOf)):
            return False
        return bool(a == b)
    pair = (id(a), id(b))
    if pair in assumed:
        return True
    assumed.add(pair)
    if isinstance(a, Schema):
        return (
            isinstance(b, Schema)
            and a.name == b.name
            and a.fields.keys() == b.fields.keys()
            and all(_desc_eq(v, b.fields[k], assumed) for k, v in a.fields.items())
        )
    if isinstance(a, SliceOf):
        return isinstance(b, SliceOf) and _desc_eq(a.elem_type, b.elem_type, assumed)
    if isinstance(a, ArrayOf):
        return (
            isinstance(b, ArrayOf)
            and a.length == b.length
            and _desc_eq(a.elem_type, b.elem_type, assumed)
        )
    return (
        isinstance(b, MapOf)
        and _desc_eq(a.key_type, b.key_type, assumed)
        and _desc_eq(a.val_type, b.val_type, assumed)
    )


def _wire_form(desc: object) -> object:
    """Return *desc* as the wire sees it: a ``SemanticType`` is its primitive."""
    while isinstance(desc, SemanticType):
        desc = desc.wire_type
    return desc


def _same_wire_type(a: object, b: object, assumed: set[tuple[int, int]]) -> bool:
    """Whether field type descriptors *a* and *b* produce the same wire type.

    This is how the encoder decides that two struct schemas are one type ID.
    Two structs are the same type when their definitions are identical: the
    same name (empty included), the same field names in the same order, and
    field types that are the same by this rule.  Primitives compare by type
    ID, a ``SemanticType`` by its wire type, a ``Marshaler`` by type name and
    kind, and collections by kind, length and element or key types, each
    element resolved first if it was given as a callable.  The comparison is
    co-inductive: a pair already under comparison counts as equal, so it ends
    for types that contain themselves.  Unlike ``==`` on a ``Schema``, field
    order counts, as it does in Go.
    """
    a, b = _wire_form(a), _wire_form(b)
    if a is b:
        return True
    if type(a) is int or type(b) is int:
        return type(a) is int and type(b) is int and a == b
    if isinstance(a, Marshaler) or isinstance(b, Marshaler):
        return a == b
    pair = (id(a), id(b))
    if pair in assumed:
        return True
    assumed.add(pair)
    if isinstance(a, Schema):
        return (
            isinstance(b, Schema)
            and a.name == b.name
            and len(a.fields) == len(b.fields)
            and all(
                na == nb and _same_wire_type(fa, fb, assumed)
                for (na, fa), (nb, fb) in zip(a.fields.items(), b.fields.items())
            )
        )
    if isinstance(a, SliceOf):
        return isinstance(b, SliceOf) and _same_wire_type(a.elem_type, b.elem_type, assumed)
    if isinstance(a, ArrayOf):
        return (
            isinstance(b, ArrayOf)
            and a.length == b.length
            and _same_wire_type(a.elem_type, b.elem_type, assumed)
        )
    if isinstance(a, MapOf):
        return (
            isinstance(b, MapOf)
            and _same_wire_type(a.key_type, b.key_type, assumed)
            and _same_wire_type(a.val_type, b.val_type, assumed)
        )
    return False


#: How many levels of collections a descriptor's hash looks into.
_HASH_DEPTH = 4


def _hashable(desc: object, depth: int = _HASH_DEPTH) -> object:
    """Return a hashable representation of a field type descriptor.

    A collection is unrolled *depth* levels deep, which ends even for one
    that contains itself and agrees with :func:`_desc_eq`: descriptors that
    describe the same type unroll the same to any depth.  A schema stands
    for itself by its name alone.
    """
    if isinstance(desc, (int, str)):
        return desc
    if isinstance(desc, Schema):
        return ("Schema", desc.name)
    if isinstance(desc, (SliceOf, MapOf, ArrayOf)):
        if depth == 0:
            return "..."
        depth -= 1
        if isinstance(desc, SliceOf):
            return ("SliceOf", _hashable(desc.elem_type, depth))
        if isinstance(desc, MapOf):
            return ("MapOf", _hashable(desc.key_type, depth), _hashable(desc.val_type, depth))
        return ("ArrayOf", _hashable(desc.elem_type, depth), desc.length)
    if isinstance(desc, Marshaler):
        return desc
    return repr(desc)


class Schema:
    """Describes a gob struct type: its Go name and an ordered mapping of field names to type descriptors.

    Field type descriptors are bootstrap type IDs (GOB_INT, GOB_STRING, etc.),
    nested Schema instances, collection descriptors (SliceOf, MapOf, ArrayOf),
    or SemanticType instances for named primitive types (GOB_DURATION, etc.).
    """

    def __init__(self, name: str, **fields: FieldType) -> None:
        self.name = name
        # Preserve insertion order (Python 3.7+ dicts are ordered)
        self.fields: dict[str, FieldType] = dict(fields)

    # A decoded recursive type (``type Node struct { Next *Node }``) has a
    # schema that contains itself; it prints as ``...`` where it recurs.
    @reprlib.recursive_repr()
    def __repr__(self) -> str:
        field_parts = ", ".join(f"{k}={v!r}" for k, v in self.fields.items())
        return f"Schema({self.name!r}, {field_parts})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Schema):
            return NotImplemented
        return _desc_eq(self, other, set())


_T = TypeVar("_T")


class SupportsRead(Protocol):
    """What :class:`~pygob.Decoder` reads from: anything with ``read(n) -> bytes``.

    A file opened ``"rb"``, a ``gzip`` or ``zipfile`` member, a subprocess's
    stdout, a socket's ``makefile("rb")``, a ``BytesIO``.
    """

    def read(self, n: int, /) -> bytes: ...


class SupportsWrite(Protocol):
    """What :class:`~pygob.Encoder` writes to: anything with ``write(b)``."""

    def write(self, b: bytes, /) -> object: ...


class GobStructBase:
    """The read-only interface shared by :class:`GobStruct` and :class:`FrozenGobStruct`.

    A decoded gob struct acts like a dict with attribute access, and carries
    its Go type name and full field schema for re-encoding.  Two structs are
    equal when their type names and fields are, whichever of the two classes
    each is, as a ``set`` and a ``frozenset`` are; a struct is also equal to a
    plain ``dict`` of its fields.  The encoder accepts either class.

    A struct decoded from an interface value also carries ``go_name``, the
    name its Go type was registered under with ``gob.Register`` (such as
    ``"main.Point"``, or ``"*main.Point"`` for a type registered as a
    pointer), which the stream sends with the value.  It is ``None`` for any
    other struct.  The encoder writes it back when the struct goes into an
    interface again.  It takes no part in equality or hashing.
    """

    gob_type: str
    gob_schema: Schema
    go_name: str | None = None
    _fields: dict[str, Any]

    def __init__(self, gob_type: str, gob_schema: Schema, **fields: Any) -> None:
        object.__setattr__(self, "gob_type", gob_type)
        object.__setattr__(self, "gob_schema", gob_schema)
        object.__setattr__(self, "_fields", dict(fields))

    @classmethod
    def _of(
        cls,
        gob_type: str,
        gob_schema: Schema,
        fields: dict[str, Any],
        go_name: str | None = None,
    ) -> GobStructBase:
        """Return a struct that owns *fields*, without copying it.

        The decoder uses this: field names come from the stream, so they need
        not be valid keyword arguments.
        """
        self = cls.__new__(cls)
        object.__setattr__(self, "gob_type", gob_type)
        object.__setattr__(self, "gob_schema", gob_schema)
        object.__setattr__(self, "_fields", fields)
        if go_name is not None:
            object.__setattr__(self, "go_name", go_name)
        return self

    # -- Mapping interface --------------------------------------------------

    def __getitem__(self, key: str) -> Any:
        return self._fields[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._fields)

    def __len__(self) -> int:
        return len(self._fields)

    def keys(self) -> KeysView[str]:
        return self._fields.keys()

    def values(self) -> ValuesView[Any]:
        return self._fields.values()

    def items(self) -> ItemsView[str, Any]:
        return self._fields.items()

    def __contains__(self, key: object) -> bool:
        return key in self._fields

    # dict() works via keys() + __getitem__, but also expose get() for convenience
    def get(self, key: str, default: Any = None) -> Any:
        return self._fields.get(key, default)

    # -- Attribute access --------------------------------------------------

    def __getattr__(self, name: str) -> Any:
        # Read _fields from __dict__, so a half-built instance (during copy
        # or unpickling) raises AttributeError instead of recursing.
        fields = self.__dict__.get("_fields")
        if fields is not None and name in fields:
            return fields[name]
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    # -- Equality and repr -------------------------------------------------

    def __eq__(self, other: object) -> bool:
        if isinstance(other, GobStructBase):
            return self.gob_type == other.gob_type and self._fields == other._fields
        if isinstance(other, dict):
            return self._fields == other
        return NotImplemented

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        field_str = ", ".join(f"{k}={v!r}" for k, v in self._fields.items())
        return f"{type(self).__name__}({self.gob_type!r}, {field_str})"


class GobStruct(GobStructBase):
    """A decoded gob struct. Acts like a dict with attribute access.

    Carries its Go type name and full field schema for re-encoding.  Its
    fields can be changed, by item or by attribute, so it is not hashable;
    :class:`FrozenGobStruct` is the hashable form a struct map key decodes to.
    ``go_name`` can be set too (Go field names are capitalized, so it never
    names a field).
    """

    def __setitem__(self, key: str, value: Any) -> None:
        self._fields[key] = value

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("gob_type", "gob_schema", "go_name", "_fields"):
            object.__setattr__(self, name, value)
        else:
            self._fields[name] = value


class FrozenGobStruct(GobStructBase):
    """An immutable, hashable gob struct: what a struct map key decodes to.

    Go allows ``map[Point]int``; a Python ``dict`` key must be hashable, so a
    struct key decodes to a ``FrozenGobStruct`` (and an array key to a
    ``tuple``, recursively).  It reads like a :class:`GobStruct` and equals one
    with the same type name and fields, but cannot be changed.  Its hash
    ignores field order.

    Go sends a struct type it first reached as a map key or element with an
    empty name, so a decoded key's ``gob_type`` may be ``""``.  To look an
    entry up, build the key with the decoded key's ``gob_type``, or use a key
    taken from iterating over the map.
    """

    def __setitem__(self, key: str, value: Any) -> None:
        raise TypeError("FrozenGobStruct does not support item assignment")

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("FrozenGobStruct is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("FrozenGobStruct is immutable")

    def __hash__(self) -> int:  # type: ignore[override]
        return hash((self.gob_type, frozenset(self._fields.items())))


class FrozenMap(Mapping[Any, Any]):
    """An immutable, hashable mapping: what a map inside a map key decodes to.

    Go allows a map in a key struct through a pointer (``type K struct{ M
    *map[string]int }``), and gob sends the map the pointer holds.  A Python
    ``dict`` key must be hashable, so inside a key such a map decodes to a
    ``FrozenMap``, as a slice decodes to a ``tuple``.  It reads like a
    ``dict``, equals any mapping with the same items, as a ``frozenset``
    equals a ``set``, and hashes as the ``frozenset`` of its items.  The
    encoder takes it for a map, so the key re-encodes.

    Go compares such a key's pointers, Python what they hold, so two Go keys
    whose maps are equal are one key here: the decoder refuses such a map
    rather than lose an entry.
    """

    __slots__ = ("_items",)

    _items: dict[Any, Any]

    def __init__(self, items: Mapping[Any, Any] | Iterable[tuple[Any, Any]] = (), **kwargs: Any) -> None:
        object.__setattr__(self, "_items", dict(items, **kwargs))

    @classmethod
    def _of(cls, items: dict[Any, Any]) -> FrozenMap:
        """Return a FrozenMap that owns *items*, without copying it."""
        self = cls.__new__(cls)
        object.__setattr__(self, "_items", items)
        return self

    def __getitem__(self, key: Any) -> Any:
        return self._items[key]

    def __iter__(self) -> Iterator[Any]:
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("FrozenMap is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("FrozenMap is immutable")

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Mapping):
            return self._items == dict(other.items())
        return NotImplemented

    def __hash__(self) -> int:
        return hash(frozenset(self._items.items()))

    def __repr__(self) -> str:
        return f"FrozenMap({self._items!r})"

    def __reduce__(self) -> tuple[type[FrozenMap], tuple[dict[Any, Any]]]:
        return (FrozenMap, (self._items,))


#: The three marshaler interfaces gob knows, by the names pygob uses for them.
MARSHALER_KINDS = ("gob", "binary", "text")


def _check_kind(kind: str) -> str:
    if kind not in MARSHALER_KINDS:
        raise ValueError(f"marshaler kind must be 'gob', 'binary' or 'text', got {kind!r}")
    return kind


class GobEncoded:
    """The marshaled bytes of a value whose Go type implements a marshaler.

    *kind* says which interface wrote them: ``"gob"`` for ``GobEncoder``,
    ``"binary"`` for ``encoding.BinaryMarshaler``, ``"text"`` for
    ``encoding.TextMarshaler``.  The decoder sets it from the stream, and the
    encoder writes a ``GobEncoded`` back with the same kind and the same
    bytes, without consulting any codec, so a value decoded without a codec
    (or one its codec could not represent) round-trips exactly.

    A ``GobEncoded`` is immutable and hashable, so it can be a ``dict`` key,
    as a Go ``map[uuid.UUID]int`` decoded without codecs needs.
    """

    __slots__ = ("type_name", "data", "kind")

    type_name: str
    data: bytes
    kind: str

    def __init__(self, type_name: str, data: bytes, kind: str = "gob") -> None:
        object.__setattr__(self, "type_name", type_name)
        object.__setattr__(self, "data", bytes(data))
        object.__setattr__(self, "kind", _check_kind(kind))

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("GobEncoded is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("GobEncoded is immutable")

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, GobEncoded):
            return NotImplemented
        return (self.type_name, self.data, self.kind) == (other.type_name, other.data, other.kind)

    def __hash__(self) -> int:
        return hash((GobEncoded, self.type_name, self.data, self.kind))

    def __repr__(self) -> str:
        return f"GobEncoded({self.type_name!r}, {self.data!r}, {self.kind!r})"

    def __reduce__(self) -> tuple[type[GobEncoded], tuple[str, bytes, str]]:
        return (GobEncoded, (self.type_name, self.data, self.kind))


class Marshaler:
    """Field type descriptor for a Go type that implements a marshaler.

    Go's ``time.Time`` is a ``GobEncoder`` and ``uuid.UUID`` a
    ``BinaryMarshaler``; on the wire each is a named blob of bytes.  Describe
    such a field by the type's unqualified Go name and its *kind*
    (``"gob"``, ``"binary"`` or ``"text"``, which must match the Go side)::

        Schema("Event", At=Marshaler("Time", "gob"), ID=Marshaler("UUID", "binary"))

    A field value is a :class:`GobEncoded`, written as it is, or any value a
    codec registered under *type_name* can encode.  Decoded schemas describe
    marshaler fields this way, so a decoded struct re-encodes as it came.
    """

    __slots__ = ("type_name", "kind")

    def __init__(self, type_name: str, kind: str = "gob") -> None:
        self.type_name = type_name
        self.kind = _check_kind(kind)

    def __repr__(self) -> str:
        return f"Marshaler({self.type_name!r}, {self.kind!r})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Marshaler):
            return NotImplemented
        return self.type_name == other.type_name and self.kind == other.kind

    def __hash__(self) -> int:
        return hash(("Marshaler", self.type_name, self.kind))


#: A field type descriptor: what a :class:`Schema` field, a collection's
#: element or key, or a :class:`GobInterface`'s concrete type is described by.
#: A bootstrap type ID (``GOB_INT`` and the other ``GOB_*`` constants), a
#: ``Schema`` for a struct, ``SliceOf``, ``MapOf`` or ``ArrayOf`` for a
#: collection, ``Marshaler`` for a marshaler type, or a ``SemanticType``.
FieldType: TypeAlias = int | Schema | SliceOf | MapOf | ArrayOf | Marshaler | SemanticType


class GobInterface:
    """A value to encode as a Go interface value, with its concrete type.

    A Go ``interface{}`` (``any``) holds a concrete value of some type, and
    gob writes that type's name, as ``gob.Register`` knows it, ahead of the
    value.  Python values do not say which Go type they are (an ``int`` could
    be ``int``, ``int64`` or ``time.Duration``), so wrap one in a
    ``GobInterface`` to put it in an interface field, slice element or map
    entry, or to encode it as a top-level interface value::

        PointSchema = Schema("Point", X=GOB_INT, Y=GOB_INT)

        GobInterface("int", GOB_INT, 42)
        GobInterface("[]string", SliceOf(GOB_STRING), ["a", "b"])
        GobInterface("map[string]int", MapOf(GOB_STRING, GOB_INT), {"a": 1})
        GobInterface("main.Point", PointSchema, {"X": 1, "Y": 2})

    *go_name* is Go's ``reflect.Type.String()`` for a type Go registers
    itself (``int``, ``string``, ``float64``, ``[]int``, ``[]uint8`` for
    ``[]byte``, ``map[string]int``), or the name the Go program passed to
    ``gob.Register``.  Go registers the basic types and slices of them, but
    not maps or other composites: the Go reader must ``gob.Register`` those.
    *wire_type* is a field type descriptor, as in a :class:`Schema`; it
    cannot be ``GOB_INTERFACE``, since an interface always holds a concrete
    type.  A struct value needs no wrapper: the encoder names it by its
    ``go_name``, the name given to ``Encoder.register``, or its bare name.

    A decoder made with ``wrap_interfaces=True`` returns every interface value
    that is not nil as a ``GobInterface``, holding the name the stream sent
    and the descriptor of the concrete type, so it re-encodes as it came.

    A ``GobInterface`` is immutable, and hashable when its value is, so it
    can be a key of a ``map[any]T``: ``int(1)`` and ``int64(1)`` are distinct
    keys, as in Go, since their names differ.
    """

    __slots__ = ("go_name", "wire_type", "value")

    go_name: str
    wire_type: FieldType
    value: Any

    def __init__(self, go_name: str, wire_type: FieldType, value: Any) -> None:
        if not isinstance(go_name, str) or not go_name:
            raise ValueError(f"GobInterface needs a Go type name, got {go_name!r}")
        if type(wire_type) is int and wire_type == GOB_INTERFACE:
            raise ValueError(
                "GobInterface cannot hold an interface type: a Go interface value "
                "always holds a concrete type"
            )
        object.__setattr__(self, "go_name", go_name)
        object.__setattr__(self, "wire_type", wire_type)
        object.__setattr__(self, "value", value)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("GobInterface is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("GobInterface is immutable")

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, GobInterface):
            return NotImplemented
        return (self.go_name, self.wire_type, self.value) == (
            other.go_name, other.wire_type, other.value
        )

    def __hash__(self) -> int:
        return hash((GobInterface, self.go_name, _hashable(self.wire_type), self.value))

    def __repr__(self) -> str:
        return f"GobInterface({self.go_name!r}, {self.wire_type!r}, {self.value!r})"

    def __reduce__(self) -> tuple[type[GobInterface], tuple[str, FieldType, Any]]:
        return (GobInterface, (self.go_name, self.wire_type, self.value))


# ---------------------------------------------------------------------------
# @gobstruct decorator
# ---------------------------------------------------------------------------

# Built-in SemanticType instances
def _make_duration() -> SemanticType:
    from pygob.codecs import duration_to_timedelta, timedelta_to_duration
    return SemanticType(
        wire_type=GOB_INT,
        python_type=_timedelta,
        encode=timedelta_to_duration,
        decode=duration_to_timedelta,
        zero=_timedelta(0),
    )

GOB_DURATION: SemanticType = _make_duration()
del _make_duration

# Maps Python annotation types to gob type IDs or SemanticType instances
_PYTHON_TO_GOB: dict[type, int | SemanticType] = {
    bool: GOB_BOOL,
    int: GOB_INT,
    UInt: GOB_UINT,
    float: GOB_FLOAT,
    bytes: GOB_BYTES,
    str: GOB_STRING,
    complex: GOB_COMPLEX,
    _timedelta: GOB_DURATION,
}

# Attribute name used to stash the Schema on decorated classes
_SCHEMA_ATTR = "__gob_schema__"



def gobstruct(name: str) -> Callable[[type[_T]], type[_T]]:
    """Decorator that attaches a gob Schema to a dataclass.

    Usage::

        @gobstruct("Point")
        @dataclass
        class Point:
            X: int
            Y: int

    The decorator inspects the dataclass field annotations to build a Schema.
    Supported annotation types: bool, int, UInt, float, bytes, str, complex,
    datetime.timedelta (→ GOB_DURATION), any class decorated with @gobstruct
    (nested struct), and any type registered via :func:`register_semantic_type`.
    """

    def decorator(cls: type[_T]) -> type[_T]:
        if not dataclasses.is_dataclass(cls):
            raise TypeError(f"@gobstruct requires a dataclass, got {cls!r}")

        field_types: dict[str, FieldType] = {}
        for f in dataclasses.fields(cls):
            annotation = f.type
            # If annotation is a string (PEP 563 / from __future__ annotations), resolve it
            if isinstance(annotation, str):
                import sys
                frame = sys._getframe(1)
                ns = {**frame.f_globals, **frame.f_locals}
                annotation = eval(annotation, ns)  # noqa: S307

            gob_type = _resolve_annotation(annotation)
            field_types[f.name] = gob_type

        setattr(cls, _SCHEMA_ATTR, Schema(name, **field_types))
        return cls

    return decorator


def schema_of(cls_or_instance: object) -> Schema:
    """Return the :class:`Schema` of an ``@gobstruct`` class or instance.

    ``@gobstruct`` keeps the schema on the class as ``__gob_schema__``, which
    a type checker cannot see (a decorator cannot declare an attribute), so
    this is the typed way to reach it::

        @gobstruct("Point")
        @dataclass
        class Point:
            X: int
            Y: int

        enc = Encoder(io.BytesIO())
        enc.register("main.Point", schema_of(Point))

    Raises:
        TypeError: if *cls_or_instance* is not an ``@gobstruct`` class or an
            instance of one.
    """
    cls = cls_or_instance if isinstance(cls_or_instance, type) else type(cls_or_instance)
    schema = getattr(cls, _SCHEMA_ATTR, None)
    if not isinstance(schema, Schema):
        raise TypeError(
            f"schema_of takes a @gobstruct class or an instance of one, got {cls_or_instance!r}"
        )
    return schema


def _resolve_annotation(annotation: Any) -> FieldType:
    """Resolve a Python type annotation to a gob type descriptor."""
    if annotation in _PYTHON_TO_GOB:
        return _PYTHON_TO_GOB[annotation]
    # Nested @gobstruct class
    schema = getattr(annotation, _SCHEMA_ATTR, None)
    if isinstance(schema, Schema):
        return schema

    # Generic aliases: list[T] → SliceOf(T), dict[K, V] → MapOf(K, V)
    origin = get_origin(annotation)
    args = get_args(annotation)

    if origin is list:
        if len(args) != 1:
            raise TypeError(
                f"list annotation requires exactly one type argument, got {annotation!r}"
            )
        return SliceOf(_resolve_annotation(args[0]))

    if origin is dict:
        if len(args) != 2:
            raise TypeError(
                f"dict annotation requires exactly two type arguments, got {annotation!r}"
            )
        return MapOf(_resolve_annotation(args[0]), _resolve_annotation(args[1]))

    raise TypeError(
        f"Cannot infer gob type for annotation {annotation!r}. "
        "Use a primitive type (int, str, float, bool, bytes, complex, UInt, timedelta), "
        "a SemanticType registered via register_semantic_type(), "
        "a @gobstruct-decorated class, list[T], or dict[K, V]."
    )
