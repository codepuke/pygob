"""Stream-oriented gob encoder: emits type definitions and values to a binary stream."""

from __future__ import annotations

import dataclasses
import reprlib
import sys
import weakref
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from pygob.codecs import Codec

from pygob.codec import (
    encode_bytes,
    encode_complex,
    encode_float,
    encode_int,
    encode_string,
    encode_uint,
)
from pygob.codecs import _check_codec, _check_codec_function
from pygob.decoder import DEFAULT_MAX_DEPTH, _check_max_depth
from pygob.exceptions import GobEncodeError
from pygob.types import (
    ArrayOf,
    FieldType,
    GobEncoded,
    GobInterface,
    GobStructBase,
    MapOf,
    Marshaler,
    Schema,
    SemanticType,
    SliceOf,
    SupportsWrite,
    UInt,
    _check_kind,
    _same_wire_type,
)
from pygob.wire import BOOL, BYTES, COMPLEX, FIRST_USER_ID, FLOAT, INT, INTERFACE, STRING, UINT


class Encoder:
    """Stream-oriented gob encoder.

    Writes a sequence of framed messages to *stream*, which may be anything
    with a ``write(b)`` method: a file opened ``"wb"``, a ``gzip`` file, a
    pipe, a ``BytesIO``. Type definitions are
    emitted automatically on first use and cached so they are never written
    more than once per type: two struct schemas are one type when they
    produce the same definition (see :meth:`register`).

    Usage::

        import io
        from pygob import Encoder, Schema, GOB_INT

        buf = io.BytesIO()
        enc = Encoder(buf)
        PointSchema = Schema("Point", X=GOB_INT, Y=GOB_INT)
        enc.encode({"X": 3, "Y": 4}, schema=PointSchema)

        # With built-in codecs for common Go types (time.Time, UUID):
        import pygob
        enc = pygob.Encoder(buf, codecs=pygob.DEFAULT_CODECS)

    *max_depth* bounds how deeply values may nest, as ``Decoder``'s does,
    and counts the same way: each struct, slice, array, map and interface
    value is a level.  So a value that encodes at a depth decodes with the
    same ``max_depth``, and the default is the decoder's, 10,000.  A deeper
    value raises ``GobEncodeError``, as does one deeper than Python's
    recursion limit allows, which binds first at the defaults.  As for the
    decoder, it must be an ``int`` of 1 or more (``TypeError`` for any other
    type, ``ValueError`` for 0 or less).
    """

    def __init__(
        self,
        stream: SupportsWrite,
        *,
        codecs: "dict[str, Codec] | None" = None,
        max_depth: int = DEFAULT_MAX_DEPTH,
    ) -> None:
        self._stream = stream
        # How deeply values may nest, counted as the decoder counts (see
        # _deeper), and how deep the value being encoded is now.
        self._max_depth = _check_max_depth(max_depth)
        self._depth = 0
        # Struct schemas are identified by the definition they produce (see
        # _representative): each schema object maps, by id(), to one
        # representative, which _schema_registry keys by identity.  The
        # representatives, one per definition, are held in _by_shape, so
        # their id()s stay theirs; any other schema object is held only by a
        # weak reference, whose callback drops its entry when it is
        # collected, so the cache grows with the definitions, not with the
        # schema objects an encoder has seen.
        self._representatives: dict[int, tuple[weakref.ref[Schema], Schema]] = {}
        self._by_shape: dict[tuple[str, tuple[str, ...]], list[Schema]] = {}
        # Maps id(representative) → assigned type ID
        self._schema_registry: dict[int, int] = {}
        # Maps collection key tuple → assigned type ID
        # Keys: ("slice", elem_type_id) or ("map", key_type_id, elem_type_id)
        self._collection_registry: dict[tuple[object, ...], int] = {}
        self._next_id: int = FIRST_USER_ID
        # While type IDs are being assigned (see _define): the definition
        # messages to send, and the registry entries to undo on failure.
        self._pending: list[bytes] | None = None
        self._undo: list[tuple[dict[Any, int], Any]] = []
        # Collection descriptors that contain themselves, keyed by identity
        # (see _collection_desc_type_id); held here so their ids stay unique.
        self._cyclic: list[SliceOf | ArrayOf | MapOf] = []
        # The collection descriptors whose element types are being resolved,
        # by id(), during a walk.
        self._resolving: set[int] = set()
        # Maps id(representative) → go_name for interface concrete types
        self._interface_registry: dict[int, str] = {}
        # Maps type_name → encode_fn for GobEncoder/BinaryMarshaler/TextMarshaler types
        self._gobencoder_registry: dict[str, Callable[[Any], bytes]] = {}
        # Maps type_name → marshaler variant: "gob", "binary", or "text" (default "gob")
        self._marshaler_type_registry: dict[str, str] = {}
        if codecs:
            for type_name, codec in codecs.items():
                codec = _check_codec(type_name, codec)
                self.register_codec(type_name, codec.encode, codec.marshaler_type)

    def register(self, go_name: str, schema: Schema) -> None:
        """Name a struct type for interface values.

        When an interface field, element or map entry holds a struct whose
        schema describes the same Go type as *schema* (a ``GobStruct``,
        ``FrozenGobStruct`` or ``@gobstruct`` instance), the encoder writes
        *go_name* as its concrete type's name, unless the struct carries a
        ``go_name`` of its own, as one decoded from an interface does.
        Without either, it writes the schema's bare name.

        Two schemas describe the same type when they produce the same
        definition: the same name, the same field names in the same order,
        and the same field types.  So ``register("a.Point", A)`` and
        ``register("b.Point", B)`` both hold for two schemas named ``Point``
        of different shapes, and a struct gets a registered name only if its
        own schema is that type.

        Args:
            go_name: The Go type name as ``gob.Register`` knows it on the Go
                side: ``"main.Point"`` for ``gob.Register(Point{})`` in
                package main, ``"*main.Point"`` for ``gob.Register(&Point{})``.
            schema: The struct's schema.
        """
        self._interface_registry[id(self._representative(schema))] = go_name

    def register_codec(
        self,
        type_name: str,
        encode_fn: Callable[[Any], bytes],
        marshaler_type: str = "gob",
    ) -> None:
        """Register a custom encoder for a GobEncoder, BinaryMarshaler, or TextMarshaler type.

        *encode_fn* converts a Python value to the type's marshaled bytes
        whenever one is encoded under *type_name*: by
        :meth:`encode_gob_encoded`, or as a struct field, element or map entry
        described by ``Marshaler(type_name, ...)``.  A ``GobEncoded`` value
        never goes through it; its bytes are written as they are.

        Args:
            type_name: The unqualified Go type name (e.g. ``"Time"``).
            encode_fn: A callable ``(value) -> bytes`` that serialises the
                Python value to the opaque byte representation expected by Go.
                An exception it raises surfaces as ``GobEncodeError``.
            marshaler_type: The Go interface the type implements: ``"gob"``
                (GobEncoder, the default), ``"binary"`` (BinaryMarshaler), or
                ``"text"`` (TextMarshaler).  Must match the Go side.

        Raises:
            ValueError: if *marshaler_type* is not one of the three.
            TypeError: if *encode_fn* is not a function: a class such as
                ``TimeCodec`` (pass ``TimeCodec.encode``) or a ``Codec``
                (pass it to ``codecs=``).
        """
        _check_codec_function(encode_fn, "encode")
        self._marshaler_type_registry[type_name] = _check_kind(marshaler_type)
        self._gobencoder_registry[type_name] = encode_fn

    def encode_gob_encoded(self, value: Any, type_name: str) -> None:
        """Encode *value* as a top-level value of a marshaler type.

        If *value* is a :class:`~pygob.types.GobEncoded` instance, its bytes
        are written as they are, with its kind.  Otherwise the codec registered
        under *type_name* produces the bytes, and the kind is the one it was
        registered with.

        Args:
            value: A ``GobEncoded`` instance, or an arbitrary Python object for
                which a codec has been registered under *type_name*.
            type_name: The Go type name to use for the wire type definition.

        Raises:
            GobEncodeError: if *value* is not a ``GobEncoded`` and no codec
                is registered for *type_name*, or the codec fails.
        """
        try:
            if isinstance(value, GobEncoded):
                desc = Marshaler(type_name, value.kind)
                data = value.data
            else:
                desc = Marshaler(type_name, self._marshaler_type_registry.get(type_name, "gob"))
                data = self._marshal(value, desc)
            type_id = self._define(desc)
        except GobEncodeError as exc:
            _finish(exc)
            raise
        self._emit_value(type_id, b"\x00" + encode_bytes(data))

    def _marshal(self, value: Any, desc: Marshaler) -> bytes:
        """Return the marshaled bytes of *value*, a value of marshaler type *desc*."""
        if isinstance(value, GobEncoded):
            if (value.type_name, value.kind) != (desc.type_name, desc.kind):
                raise GobEncodeError(
                    f"{value!r} cannot stand for a value of marshaler type "
                    f"{desc.type_name!r} ({desc.kind})"
                )
            return value.data
        encode_fn = self._gobencoder_registry.get(desc.type_name)
        if encode_fn is None:
            raise GobEncodeError(
                f"no encoder registered for marshaler type {desc.type_name!r}; "
                "call register_codec(type_name, encode_fn) first, "
                "or pass a GobEncoded instance"
            )
        try:
            data = encode_fn(value)
        except GobEncodeError:
            raise
        except Exception as exc:
            raise GobEncodeError(
                f"codec for {desc.type_name!r} rejected {value!r}: {exc}"
            ) from exc
        if not isinstance(data, (bytes, bytearray)):
            raise GobEncodeError(
                f"codec for {desc.type_name!r} returned {type(data).__name__}, not bytes"
            )
        return bytes(data)

    def _emit_type_definition(self, schema: Schema) -> int:
        """Ensure a type definition for *schema* is emitted; return its type ID.

        Idempotent: calling this multiple times with the same schema emits the
        type definition only once.  See :meth:`_define`.

        Args:
            schema: A Schema describing a gob struct type.

        Returns:
            The type ID assigned to *schema*.
        """
        return self._define(schema)

    def _define(self, field_desc: FieldType) -> int:
        """Return the type ID for *field_desc*, first sending the definitions it needs.

        Like Go's encoder, a struct type gets its ID before the types of its
        fields do, and its definition is sent before theirs.  That is what
        lets a type refer to itself (``type Node struct { Next *Node }``) or
        to a type that refers back to it: by the time the walk reaches the
        reference, the type already has an ID.  The definitions are collected
        during the walk and written once it completes, so a walk that fails
        part way (an unsupported field type, say) writes nothing and leaves
        no ID assigned.

        Args:
            field_desc: A bootstrap type ID, ``Schema``, ``SliceOf``,
                ``MapOf``, ``ArrayOf`` or ``SemanticType``.

        Raises:
            GobEncodeError: if a descriptor in the type graph is not supported.
        """
        return self._walk(lambda: self._type_id(field_desc))

    def _walk(self, assign: Callable[[], int]) -> int:
        """Run *assign*, which assigns type IDs, then write the definitions it queued."""
        if self._pending is not None:  # already inside a walk
            return assign()
        self._pending = []
        try:
            type_id = assign()
        except BaseException:
            for registry, key in reversed(self._undo):
                del registry[key]
            self._next_id -= len(self._undo)
            raise
        finally:
            pending, self._pending = self._pending, None
            self._undo = []
        for message in pending:
            self._stream.write(encode_uint(len(message)))
            self._stream.write(message)
        return type_id

    def _new_id(self, registry: dict[Any, int], key: Any) -> int:
        """Assign the next type ID to *key* in *registry* (during a walk)."""
        type_id = self._next_id
        self._next_id += 1
        registry[key] = type_id
        self._undo.append((registry, key))
        return type_id

    def _type_id(self, field_desc: FieldType) -> int:
        """Return the type ID for *field_desc*, queueing any new definitions (during a walk)."""
        if isinstance(field_desc, Schema):
            return self._struct_type_id(field_desc)
        if isinstance(field_desc, (SliceOf, ArrayOf, MapOf)):
            return self._collection_desc_type_id(field_desc)
        if isinstance(field_desc, Marshaler):
            name, kind = field_desc.type_name, field_desc.kind
            return self._collection_type_id(
                ("marshaler", name, kind),
                lambda tid: self._encode_gob_encoder_wire_type(name, tid, kind),
            )
        if isinstance(field_desc, SemanticType):
            return field_desc.wire_type
        if type(field_desc) is int and BOOL <= field_desc <= INTERFACE:
            return field_desc
        raise GobEncodeError(f"unsupported field type descriptor: {field_desc!r}")

    def _representative(self, schema: Schema) -> Schema:
        """Return the schema that stands for every schema of *schema*'s type.

        Two struct schemas get one type ID exactly when the definitions they
        produce are identical: the same name (empty included), the same field
        names in the same order, and field types that are the same wire type
        (see ``_same_wire_type``).  So two types that share a bare name, as
        Go's ``a.Point`` and ``b.Point`` do, never share an ID, and two
        descriptors of one type always do: Go refuses a field whose type
        reaches one of its types through two IDs.  The first schema met of
        each definition becomes its representative; a schema object is
        compared once, then found by identity.
        """
        key = id(schema)
        known = self._representatives.get(key)
        if known is not None and known[0]() is schema:
            return known[1]
        group = self._by_shape.setdefault((schema.name, tuple(schema.fields)), [])
        for rep in group:
            if _same_wire_type(schema, rep, set()):
                break
        else:
            rep = schema
            group.append(schema)
        cache = self._representatives

        def forget(ref: weakref.ref[Schema]) -> None:
            # The schema is being collected, before its id() can be reused.
            entry = cache.get(key)
            if entry is not None and entry[0] is ref:
                del cache[key]

        cache[key] = (weakref.ref(schema, forget), rep)
        return rep

    def _registered_id(self, schema: Schema) -> int | None:
        """Return the type ID struct *schema*'s type has on this stream, if any."""
        return self._schema_registry.get(id(self._representative(schema)))

    def _struct_type_id(self, schema: Schema) -> int:
        """Return the type ID of struct *schema*, queueing its definition first if new."""
        key = id(self._representative(schema))
        type_id = self._schema_registry.get(key)
        if type_id is not None:
            return type_id
        type_id = self._new_id(self._schema_registry, key)
        # Hold this definition's place ahead of its fields' definitions.
        assert self._pending is not None
        slot = len(self._pending)
        self._pending.append(b"")
        fields = [(name, self._type_id(desc)) for name, desc in schema.fields.items()]
        self._pending[slot] = encode_int(-type_id) + self._encode_struct_wire_type(
            schema.name, fields, type_id
        )
        return type_id

    def _collection_desc_type_id(self, desc: SliceOf | ArrayOf | MapOf) -> int:
        """Return the type ID of collection *desc*, queueing its definition first if new.

        A collection is identified by its structure, as Go identifies an
        unnamed type: ``SliceOf(GOB_INT)`` is one type however many
        descriptors say so, and its element's ID comes first.  A collection
        that contains itself (Go's ``type S []S``, ``SliceOf(lambda: S)``)
        has no structure to name before its own ID, so when the walk comes
        back to the same descriptor while still resolving its element, the
        descriptor gets its ID there, as in Go, and is identified by
        reference from then on.
        """
        ident = ("cyclic", id(desc))
        type_id = self._collection_registry.get(ident)
        if type_id is not None:
            return type_id
        if id(desc) in self._resolving:
            self._cyclic.append(desc)
            return self._new_id(self._collection_registry, ident)
        self._resolving.add(id(desc))
        try:
            key: tuple[object, ...]
            wire: Callable[[int], bytes]
            if isinstance(desc, SliceOf):
                elem_id = self._type_id(desc.elem_type)
                key = ("slice", elem_id)
                wire = lambda tid: self._encode_slice_wire_type(elem_id, tid)
            elif isinstance(desc, ArrayOf):
                elem_id, length = self._type_id(desc.elem_type), desc.length
                key = ("array", elem_id, length)
                wire = lambda tid: self._encode_array_wire_type(elem_id, length, tid)
            else:
                key_id = self._type_id(desc.key_type)
                val_id = self._type_id(desc.val_type)
                key = ("map", key_id, val_id)
                wire = lambda tid: self._encode_map_wire_type(key_id, val_id, tid)
        finally:
            self._resolving.discard(id(desc))
        type_id = self._collection_registry.get(ident)
        if type_id is not None:  # its element led back to it: its ID is reserved
            assert self._pending is not None
            self._pending.append(encode_int(-type_id) + wire(type_id))
            return type_id
        return self._collection_type_id(key, wire)

    def _collection_type_id(self, key: tuple[object, ...], wire: Callable[[int], bytes]) -> int:
        """Return the type ID registered under *key*, queueing a definition built by *wire* if new."""
        type_id = self._collection_registry.get(key)
        if type_id is None:
            type_id = self._new_id(self._collection_registry, key)
            assert self._pending is not None
            self._pending.append(encode_int(-type_id) + wire(type_id))
        return type_id

    def _emit_value(self, type_id: int, payload: bytes | bytearray) -> None:
        """Write a framed value message.

        Format: ``uint(byteCount) int(type_id) payload``

        Args:
            type_id: The positive gob type ID identifying the value's type.
            payload: The encoded value bytes (not including the type_id header).
        """
        header = encode_int(type_id)
        self._stream.write(encode_uint(len(header) + len(payload)) + header)
        self._stream.write(bytes(payload))

    def encode(
        self,
        value: object,
        *,
        schema: Schema | None = None,
        elem_type: FieldType | None = None,
        key_type: FieldType | None = None,
        array_length: int | None = None,
    ) -> None:
        """Encode a top-level value and write it to the stream.

        When *schema* is provided, *value* is encoded as a gob struct using
        that schema: a ``dict`` of its fields, or a ``GobStruct``,
        ``FrozenGobStruct`` or ``@gobstruct`` instance of the same type.  The
        type definition is emitted automatically on first use (idempotent
        across calls).

        Without *schema*, the following types are supported:

        * Scalars: ``bool``, ``UInt``, ``int``, ``float``, ``complex``,
          ``str``, ``bytes`` (or ``bytearray``, ``memoryview``):
          singleton-wrapped.
        * ``list`` → gob slice (default) or gob array when *array_length* is
          given.  Element type is inferred from the first element, or may be
          supplied via *elem_type* (required for empty lists).
        * ``tuple`` → gob array of its length, as a decoded array map key is.
        * ``dict`` (or any other mapping) → gob map.  Key and element types
          are inferred from the first entry, or may be supplied via
          *key_type* / *elem_type* (both required for empty dicts).
        * ``GobStruct`` or ``@gobstruct`` dataclass — struct encoding.
        * ``GobInterface`` — a top-level interface value (type ID 8), as Go's
          ``Encode(&x)`` with ``x`` of type ``any`` writes one, and ``None``
          a nil one.

        A list's elements, or a dict's keys or values, are interfaces if any
        of them is ``None`` or a ``GobInterface``, as in a decoded ``[]any``.

        Every value is checked against the kind of its slot: a Go ``bool``
        takes only a ``bool``, an ``int`` or ``uint`` an ``int`` (not a
        ``bool``) within its 64-bit range, a struct a ``dict`` whose keys are
        all fields of the schema, and so on (see the type mapping in the
        docs).  The error names the slot.

        Args:
            value: The Python value to encode.
            schema: Optional Schema for struct encoding.
            elem_type: The field type descriptor of a list's or dict's
                elements (e.g. ``GOB_INT``, a ``Schema``, ``SliceOf(...)``).
                Required when *value* is an empty list/dict.
            key_type: The field type descriptor of a dict's keys.  Required
                when *value* is an empty dict.
            array_length: When set, encode a ``list`` as a fixed-size gob
                array of this length rather than as a slice.  The list must
                have exactly *array_length* elements.

        Raises:
            GobEncodeError: if *value* is not a supported type, does not fit
                its schema or slot, or a collection type cannot be inferred.
        """
        self._depth = 0
        try:
            self._encode_top(value, schema, elem_type, key_type, array_length)
        except GobEncodeError as exc:
            _finish(exc)
            raise
        except RecursionError:
            raise GobEncodeError(
                "value nests deeper than Python's recursion limit "
                f"({sys.getrecursionlimit()}) allows"
            ) from None

    def _encode_top(
        self,
        value: object,
        schema: Schema | None,
        elem_type: FieldType | None,
        key_type: FieldType | None,
        array_length: int | None,
    ) -> None:
        """Encode a top-level value: the body of :meth:`encode`."""
        if schema is not None:
            if not isinstance(value, dict):
                self._check_struct(value, schema)
            type_id = self._emit_type_definition(schema)
            self._deeper()
            self._emit_value(type_id, self._encode_struct_payload(value, schema))
            return

        if value is None:
            # A top-level nil interface, as Go's Encode(&x) with x a nil any
            # writes it: interface type ID, singleton marker, empty name.
            self._deeper()
            self._emit_value(INTERFACE, b"\x00\x00")
            return

        if isinstance(value, GobEncoded):
            self.encode_gob_encoded(value, value.type_name)
            return

        if isinstance(value, GobInterface):
            # A top-level interface value, as Go's Encode(&x) with x of type
            # any writes it: interface type ID, singleton marker, the value.
            payload = bytearray(b"\x00")
            self._deeper()
            self._put_interface(value, payload)
            self._emit_value(INTERFACE, payload)
            return

        carried = _carried_schema(value)
        if carried is not None:  # a GobStruct, FrozenGobStruct or @gobstruct instance
            type_id = self._emit_type_definition(carried)
            self._deeper()
            self._emit_value(type_id, self._encode_struct_payload(value, carried))
            return

        scalar = _infer_scalar(value)
        if scalar is not None:
            payload = bytearray(b"\x00")
            self._put(value, scalar, payload)
            self._emit_value(scalar, payload)
        elif isinstance(value, (list, tuple)):
            if isinstance(value, tuple) and array_length is None:
                array_length = len(value)  # a tuple is an array, as a decoded array key is
            if array_length is not None and len(value) != array_length:
                raise GobEncodeError(
                    f"array of length {array_length} needs exactly {array_length} "
                    f"elements, got {len(value)} (array_length={array_length})"
                )
            resolved_elem = self._resolve_elem_type(value, elem_type, type(value).__name__)
            elem_type_id = self._define(resolved_elem)
            if array_length is not None:
                type_id = self._emit_array_type_definition(elem_type_id, array_length)
            else:
                type_id = self._emit_slice_type_definition(elem_type_id)
            payload = bytearray(b"\x00")
            self._deeper()
            self._put_list(value, resolved_elem, payload)
            self._emit_value(type_id, payload)
        elif isinstance(value, Mapping):
            resolved_key = key_type if key_type is not None else (
                self._infer_position(value.keys()) if value else None
            )
            resolved_elem_d = elem_type if elem_type is not None else (
                self._infer_position(value.values()) if value else None
            )
            if resolved_key is None or resolved_elem_d is None:
                raise GobEncodeError(
                    "cannot encode empty dict without key_type and elem_type; "
                    "pass key_type=GOB_STRING, elem_type=GOB_INT etc."
                )
            key_type_id = self._define(resolved_key)
            elem_type_id_d = self._define(resolved_elem_d)
            type_id = self._emit_map_type_definition(key_type_id, elem_type_id_d)
            payload = bytearray(b"\x00")
            self._deeper()
            self._put_map(value, resolved_key, resolved_elem_d, payload)
            self._emit_value(type_id, payload)
        else:
            raise GobEncodeError(
                f"unsupported type for encode: {type(value).__name__!r}"
            )

    # -----------------------------------------------------------------------
    # Struct value encoding helpers
    # -----------------------------------------------------------------------

    def _is_zero_value(self, value: Any, field_desc: FieldType) -> bool:
        """Return True if *value* is the gob zero value for *field_desc*.

        Zero-valued fields are omitted from the encoded struct per the gob
        protocol, which decides per kind, as Go's encoder does.  ``None``
        (e.g. from a missing dict key) is always zero: a nil pointer, map or
        interface.  A slice is zero when it is empty (Go: ``Len() == 0``).  A
        map is sent even when empty, as Go sends one so that the receiver
        can write to it, and an array or a struct is always sent.  A value
        that is not of the field's kind is never zero, so that encoding it
        raises: ``False`` in an ``int`` field is refused, not left out.

        Args:
            value: The field value to check.
            field_desc: A field type descriptor.

        Returns:
            True if the field should be omitted from the encoded output.
        """
        if value is None:
            return True
        if type(field_desc) is int:
            if field_desc == BOOL:
                return value is False
            if field_desc == STRING:
                return isinstance(value, str) and not value
            if field_desc == BYTES:
                return isinstance(value, (bytes, bytearray, memoryview)) and not len(value)
            if isinstance(value, bool):
                return False
            if field_desc in (INT, UINT):
                return isinstance(value, int) and value == 0
            if field_desc == FLOAT:
                return isinstance(value, (int, float)) and value == 0
            if field_desc == COMPLEX:
                return isinstance(value, (int, float, complex)) and value == 0
            return False
        if isinstance(field_desc, SliceOf):
            return isinstance(value, (list, tuple)) and not value
        if isinstance(field_desc, SemanticType):
            try:
                return bool(value == field_desc.zero)
            except Exception as exc:
                raise GobEncodeError(
                    f"comparing {_short(value)} with its SemanticType's zero failed: {exc}"
                ) from exc
        return False

    def _encode_field_value(self, value: Any, field_desc: FieldType) -> bytes:
        """Return the encoding of one value of *field_desc*; see :meth:`_put`."""
        out = bytearray()
        self._put(value, field_desc, out)
        return bytes(out)

    def _put(self, value: Any, field_desc: FieldType, out: bytearray) -> None:
        """Append the encoding of one value of *field_desc* to *out*.

        That is a struct field's value, an element, a map key or value.  A
        struct is its field sequence, with no singleton marker.  Every value
        is appended to one buffer, so encoding is linear in the size of the
        value however deeply it nests.

        Raises:
            GobEncodeError: for unsupported, unrecognised, or mismatched types.
        """
        if type(field_desc) is int:
            put_scalar = _SCALAR_WRITERS.get(field_desc)
            if put_scalar is not None:
                put_scalar(value, out)
                return
        elif isinstance(field_desc, Marshaler):
            out += encode_bytes(self._marshal(value, field_desc))
            return
        elif isinstance(field_desc, SemanticType):
            try:
                wire_value = field_desc.encode(value)
            except GobEncodeError:
                raise
            except Exception as exc:
                raise GobEncodeError(
                    f"SemanticType encode failed for value {_short(value)}: {exc}"
                ) from exc
            self._put(wire_value, field_desc.wire_type, out)
            return
        # A struct, slice, array, map or interface: one level deeper.
        self._deeper()
        try:
            self._put_composite(value, field_desc, out)
        finally:
            self._depth -= 1

    def _deeper(self) -> None:
        """Count one more level of nesting, or raise if that is past ``max_depth``.

        Each struct, slice, array, map and interface value is a level, nil
        and empty ones included, and a scalar or marshaler value is none, as
        the decoder counts them.
        """
        if self._depth >= self._max_depth:
            raise GobEncodeError(f"value nests deeper than max_depth ({self._max_depth})")
        self._depth += 1

    def _put_composite(self, value: Any, field_desc: FieldType, out: bytearray) -> None:
        """Append a struct, slice, array, map or interface value to *out* (see :meth:`_put`)."""
        if type(field_desc) is int and field_desc == INTERFACE:
            self._put_interface(value, out)
            return
        if isinstance(field_desc, Schema):
            if not isinstance(value, dict):
                self._check_struct(value, field_desc)
            self._put_struct(value, field_desc, out)
            return
        if isinstance(field_desc, SliceOf):
            if not isinstance(value, (list, tuple)):
                raise _wrong("slice", "a list or tuple", value)
            self._put_list(value, field_desc.elem_type, out)
            return
        if isinstance(field_desc, ArrayOf):
            if not isinstance(value, (list, tuple)):
                raise _wrong(f"array [{field_desc.length}]", "a list or tuple", value)
            if len(value) != field_desc.length:
                raise GobEncodeError(
                    f"array of length {field_desc.length} needs exactly "
                    f"{field_desc.length} elements, got {len(value)}"
                )
            self._put_list(value, field_desc.elem_type, out)
            return
        if isinstance(field_desc, MapOf):
            if not isinstance(value, Mapping):
                raise _wrong("map", "a mapping such as a dict", value)
            self._put_map(value, field_desc.key_type, field_desc.val_type, out)
            return
        raise GobEncodeError(f"unsupported field type descriptor: {field_desc!r}")

    def _put_list(self, value: list[Any] | tuple[Any, ...], elem_type: FieldType, out: bytearray) -> None:
        """Append a slice's or an array's count and elements to *out*."""
        out += encode_uint(len(value))
        index = 0
        try:
            for index, item in enumerate(value):
                self._put(item, elem_type, out)
        except GobEncodeError as exc:
            _locate(exc, ("index", index))
            raise

    def _put_map(
        self, value: Mapping[Any, Any], key_type: FieldType, val_type: FieldType, out: bytearray
    ) -> None:
        """Append a map's count and entries to *out*."""
        out += encode_uint(len(value))
        for k, v in value.items():
            try:
                self._put(k, key_type, out)
            except GobEncodeError as exc:
                _locate(exc, ("key", k))
                raise
            try:
                self._put(v, val_type, out)
            except GobEncodeError as exc:
                _locate(exc, ("value", k))
                raise

    def _check_struct(self, value: Any, schema: Schema) -> None:
        """Check that *value*, which is not a dict, can be a struct of *schema*.

        A ``GobStruct``, ``FrozenGobStruct`` or ``@gobstruct`` instance
        carries its own schema, which must describe the same type as
        *schema* (see :meth:`_representative`).
        """
        carried = _carried_schema(value)
        if carried is None:
            raise _wrong(
                f"struct {schema.name!r}",
                "a dict, GobStruct, FrozenGobStruct or @gobstruct instance",
                value,
            )
        if carried is not schema and self._representative(carried) is not self._representative(schema):
            raise GobEncodeError(
                f"Go struct {schema.name!r} cannot take a {type(value).__name__} of "
                f"another type: its schema is {_short(carried)}"
            )

    def _encode_struct_payload(self, value: Any, schema: Schema) -> bytes:
        """Return a struct value's field sequence; see :meth:`_put_struct`."""
        out = bytearray()
        self._put_struct(value, schema, out)
        return bytes(out)

    def _put_struct(self, value: Any, schema: Schema, out: bytearray) -> None:
        """Append a struct value, as a delta-encoded field sequence, to *out*.

        Fields with zero values are omitted.  The sequence is terminated with
        a single ``0x00`` byte per the gob struct encoding protocol.  A dict
        or a ``GobStruct`` may hold only fields of *schema*: a key it lacks
        is an error, not a field to drop.

        Args:
            value: A dict, ``GobStruct``, or ``@gobstruct`` dataclass.
            schema: The Schema describing the struct's fields and types.
            out: The buffer to append to.
        """
        fields = schema.fields
        prev = -1
        name = ""
        if isinstance(value, (dict, GobStructBase)):
            get = value.get
            present = 0
            try:
                for index, (name, desc) in enumerate(fields.items()):
                    field_value = get(name, _MISSING)
                    if field_value is _MISSING:
                        continue
                    present += 1
                    if self._is_zero_value(field_value, desc):
                        continue
                    out += encode_uint(index - prev)
                    self._put(field_value, desc, out)
                    prev = index
            except GobEncodeError as exc:
                _locate(exc, ("field", schema.name, name))
                raise
            if present != len(value):
                unknown = [k for k in value if k not in fields]
                raise GobEncodeError(
                    f"struct {schema.name!r} has no field"
                    f"{'s' if len(unknown) > 1 else ''} "
                    f"{', '.join(_short(k) for k in unknown[:5])}"
                    f"{', ...' if len(unknown) > 5 else ''} "
                    + (f"(its fields: {', '.join(fields)})" if fields else "(it has no fields)")
                )
        else:  # an @gobstruct instance: its fields are its class's
            try:
                for index, (name, desc) in enumerate(fields.items()):
                    try:
                        field_value = getattr(value, name, None)
                    except Exception as exc:
                        raise GobEncodeError(f"reading the field failed: {exc}") from exc
                    if self._is_zero_value(field_value, desc):
                        continue
                    out += encode_uint(index - prev)
                    self._put(field_value, desc, out)
                    prev = index
            except GobEncodeError as exc:
                _locate(exc, ("field", schema.name, name))
                raise
        out += b"\x00"  # struct terminator

    def _put_interface(self, value: Any, out: bytearray) -> None:
        """Append one interface value: a struct field, element, or map entry typed ``interface{}``.

        On the wire an interface value is the concrete type's registered Go
        name, the definitions of any types the receiver has not seen, the
        concrete type ID, and the value prefixed by its byte count.

        This method sends the concrete type's definition (and those of the
        types inside it) as type-definition messages of their own, through
        :meth:`_emit_type_definition`.  They reach the stream ahead of the
        message carrying this value, which is written only once the whole
        value is encoded, so the value itself never carries a definition,
        however deeply interfaces nest, and its byte count is exact.  Go's
        decoder reads any number of definitions before a value.

        A struct goes in under the first name it has of: its ``go_name``
        (set by the decoder on a struct that came out of an interface), the
        name :meth:`register` gave its schema's type, and the schema's bare
        name.  The bare name is what Go's ``gob.RegisterName("Point", ...)``
        registers; ``gob.Register(Point{})`` registers ``main.Point``.

        Args:
            value: ``None`` for a nil interface; a :class:`GobInterface`,
                which names its concrete type; or a ``GobStruct``,
                ``FrozenGobStruct`` or ``@gobstruct`` dataclass, named as
                above.
            out: The buffer to append to.

        Raises:
            GobEncodeError: if the value is neither, or is a struct with no
                name at all.
        """
        if value is None:
            out += b"\x00"  # nil interface: an empty type name
            return
        body = bytearray()
        if isinstance(value, GobInterface):
            desc = value.wire_type
            go_name = value.go_name
            name = _interface_name(go_name)
            try:
                concrete_type_id = self._define(desc)
                if isinstance(desc, Schema):
                    self._put(value.value, desc, body)
                else:
                    # As at the top level, a value that is not a struct is sent as
                    # a singleton: field delta 0, then the value, zero or not.
                    body += b"\x00"
                    self._put(value.value, desc, body)
            except GobEncodeError as exc:
                _locate(exc, ("iface", go_name))
                raise
        else:
            schema = _carried_schema(value)
            if schema is None:
                raise GobEncodeError(
                    f"interface value must be a GobInterface, a GobStruct or a @gobstruct "
                    f"dataclass, got {type(value).__name__!r}; wrap it with its Go type, "
                    f"such as GobInterface('int', GOB_INT, 42)"
                )
            carried = value.go_name if isinstance(value, GobStructBase) else None
            go_name = carried or self._interface_registry.get(
                id(self._representative(schema)), schema.name
            )
            if not go_name:
                raise GobEncodeError(
                    "a struct with no type name cannot go in an interface; wrap it "
                    "with the name Go registered, such as "
                    "GobInterface('main.Point', schema, value)"
                )
            name = _interface_name(go_name)
            concrete_type_id = self._emit_type_definition(schema)
            try:
                self._deeper()  # the struct inside the interface
                try:
                    self._put_struct(value, schema, body)
                finally:
                    self._depth -= 1
            except GobEncodeError as exc:
                _locate(exc, ("iface", go_name))
                raise
        out += name
        out += encode_int(concrete_type_id)
        out += encode_uint(len(body))
        out += body

    # -----------------------------------------------------------------------
    # Collection type helpers
    # -----------------------------------------------------------------------

    @staticmethod
    def _infer_type_id(value: Any) -> int:
        """Infer the bootstrap gob type ID for a scalar Python value.

        Args:
            value: A scalar Python value.

        Returns:
            A bootstrap type ID constant (BOOL, INT, UINT, etc.).

        Raises:
            GobEncodeError: if no mapping exists for the value's type.
        """
        scalar = _infer_scalar(value)
        if scalar is None:
            raise GobEncodeError(
                f"cannot infer gob type for {type(value).__name__!r}; "
                "pass elem_type= or key_type= explicitly"
            )
        return scalar

    def _infer_field_desc(self, value: Any) -> FieldType:
        """Infer a field descriptor for *value*.

        Extends :meth:`_infer_type_id` to also handle ``GobStruct``,
        ``FrozenGobStruct`` and ``@gobstruct``-decorated dataclass instances,
        ``GobEncoded``, ``GobInterface`` and tuples.

        Args:
            value: A Python value.

        Returns:
            A bootstrap type ID (int) for scalar types, a ``Schema`` for
            struct types, a ``Marshaler`` for a ``GobEncoded``,
            ``GOB_INTERFACE`` for a ``GobInterface``, or an ``ArrayOf`` for a
            tuple.

        Raises:
            GobEncodeError: if no mapping exists for the value's type.
        """
        carried = _carried_schema(value)
        if carried is not None:
            return carried
        if isinstance(value, GobEncoded):
            return Marshaler(value.type_name, value.kind)
        if isinstance(value, GobInterface):
            return INTERFACE
        if isinstance(value, tuple):
            if not value:
                raise GobEncodeError(
                    "cannot infer the element type of an empty tuple; pass key_type= "
                    "or elem_type= explicitly"
                )
            return ArrayOf(self._infer_field_desc(value[0]), len(value))
        return self._infer_type_id(value)

    def _resolve_elem_type(
        self, value: list[Any] | tuple[Any, ...], elem_type: FieldType | None, label: str
    ) -> FieldType:
        """Return the element field descriptor for *value*, inferring from the first element if needed.

        Args:
            value: The collection whose element type to resolve.
            elem_type: Caller-supplied override (may be None).
            label: Human-readable collection kind for error messages.

        Returns:
            The elements' field type descriptor.

        Raises:
            GobEncodeError: if *value* is empty and *elem_type* is None.
        """
        if elem_type is not None:
            return elem_type
        if not value:
            raise GobEncodeError(
                f"cannot encode empty {label} without elem_type; "
                "pass elem_type=GOB_INT etc."
            )
        return self._infer_position(value)

    def _infer_position(self, items: Iterable[Any]) -> FieldType:
        """Infer the type of a top-level collection's elements, keys or values.

        A ``None`` can only be a nil interface, and a ``GobInterface`` is an
        interface value, so if any item is one, every item is in an
        interface, as a decoded ``[]any`` or ``map[any]T`` holds them.
        Otherwise the first item says what they all are.
        """
        first: Any = _MISSING
        for item in items:
            if item is None or isinstance(item, GobInterface):
                return INTERFACE
            if first is _MISSING:
                first = item
        return self._infer_field_desc(first)

    def _emit_slice_type_definition(self, elem_type_id: int) -> int:
        """Ensure a SliceWireType definition is emitted and return its type ID.

        Args:
            elem_type_id: Type ID of the slice's element type.

        Returns:
            The type ID assigned to this slice type.
        """
        return self._walk(lambda: self._collection_type_id(
            ("slice", elem_type_id), lambda tid: self._encode_slice_wire_type(elem_type_id, tid)
        ))

    def _emit_array_type_definition(self, elem_type_id: int, length: int) -> int:
        """Ensure an ArrayWireType definition is emitted and return its type ID.

        Args:
            elem_type_id: Type ID of the array's element type.
            length: The fixed number of elements in the array.

        Returns:
            The type ID assigned to this array type.
        """
        return self._walk(lambda: self._collection_type_id(
            ("array", elem_type_id, length),
            lambda tid: self._encode_array_wire_type(elem_type_id, length, tid),
        ))

    def _emit_map_type_definition(self, key_type_id: int, elem_type_id: int) -> int:
        """Ensure a MapWireType definition is emitted and return its type ID.

        Args:
            key_type_id: Type ID of the map's key type.
            elem_type_id: Type ID of the map's element type.

        Returns:
            The type ID assigned to this map type.
        """
        return self._walk(lambda: self._collection_type_id(
            ("map", key_type_id, elem_type_id),
            lambda tid: self._encode_map_wire_type(key_type_id, elem_type_id, tid),
        ))

    def _emit_gob_encoder_type_definition(self, type_name: str) -> int:
        """Ensure a marshaler WireType definition is emitted for *type_name*; return its type ID.

        The wire field variant (GobEncoderT/BinaryMarshalerT/TextMarshalerT) is
        determined by the *marshaler_type* registered via ``register_codec`` or
        the ``codecs=`` constructor kwarg (default: ``"gob"`` = GobEncoderT).
        """
        return self._define(Marshaler(type_name, self._marshaler_type_registry.get(type_name, "gob")))

    # -----------------------------------------------------------------------
    # Wire type encoding helpers
    # -----------------------------------------------------------------------

    def _encode_struct_wire_type(
        self, name: str, fields: list[tuple[str, int]], type_id: int
    ) -> bytes:
        """Encode a struct type as a WireType struct (StructT variant at field position 2).

        The WireType outer struct encodes field 2 (StructT) using a delta of 3
        (advancing from the conceptual starting position of -1 to field index 2).

        Args:
            name: The struct's Go type name.
            fields: Its fields' names and type IDs, in order.
            type_id: The type ID that will be embedded in the CommonType.id field.

        Returns:
            The encoded wireType bytes (outer WireType struct, including its
            terminator, but *not* the framing byte-count or the type-id prefix).
        """
        struct_bytes = self._encode_struct_wire_type_fields(name, fields, type_id)
        # WireType outer: delta=3 (field 2 = StructT), inline StructWireType, terminator
        return encode_uint(3) + struct_bytes + encode_uint(0)

    def _encode_struct_wire_type_fields(
        self, name: str, fields: list[tuple[str, int]], type_id: int
    ) -> bytes:
        """Encode the fields of a StructWireType struct inline.

        Field 0 = CommonType (name + id), field 1 = Fields (count + FieldWireTypes).

        Args:
            name: The struct's Go type name.
            fields: Its fields' names and type IDs, in order.
            type_id: The type ID for the CommonType.id field.

        Returns:
            The encoded StructWireType bytes including its own struct terminator.
        """
        common_bytes = self._encode_common_type(name, type_id)
        fields_payload = encode_uint(len(fields))
        for field_name, field_type_id in fields:
            fields_payload += self._encode_field_wire_type(field_name, field_type_id)

        result = encode_uint(1) + common_bytes     # delta=1 → field 0 (CommonType)
        result += encode_uint(1) + fields_payload  # delta=1 → field 1 (Fields)
        result += encode_uint(0)                   # struct terminator
        return result

    def _encode_common_type(self, name: str, type_id: int) -> bytes:
        """Encode a CommonType struct (Name string, Id typeId) inline.

        An empty *name* is the gob zero value for string and is omitted per
        the struct-encoding protocol (used by slice, array, and map types).

        Args:
            name: The Go type name (empty string for anonymous collection types).
            type_id: The assigned gob type ID.

        Returns:
            The encoded CommonType bytes including its struct terminator.
        """
        result = b""
        if name:
            result += encode_uint(1) + encode_string(name)   # delta=1 → field 0 (Name)
            result += encode_uint(1) + encode_int(type_id)   # delta=1 → field 1 (Id)
        else:
            # Name is empty (zero value) — skip directly to field 1 (Id)
            result += encode_uint(2) + encode_int(type_id)   # delta=2 → field 1 (Id)
        result += encode_uint(0)                              # struct terminator
        return result

    def _encode_slice_wire_type(self, elem_type_id: int, type_id: int) -> bytes:
        """Encode a SliceWireType as a WireType struct (field 1 = SliceT).

        Args:
            elem_type_id: Bootstrap type ID for the element type.
            type_id: The type ID embedded in the CommonType.

        Returns:
            Encoded WireType bytes (outer struct, including terminators).
        """
        common_bytes = self._encode_common_type("", type_id)
        slice_bytes = (
            encode_uint(1) + common_bytes                       # delta=1 → field 0 (CommonType)
            + encode_uint(1) + encode_int(elem_type_id)         # delta=1 → field 1 (Elem)
            + encode_uint(0)                                    # SliceWireType terminator
        )
        # WireType field 1 = SliceT: delta from starting position -1 = 2
        return encode_uint(2) + slice_bytes + encode_uint(0)

    def _encode_array_wire_type(self, elem_type_id: int, length: int, type_id: int) -> bytes:
        """Encode an ArrayWireType as a WireType struct (field 0 = ArrayT).

        Args:
            elem_type_id: Bootstrap type ID for the element type.
            length: The fixed number of elements in the array.
            type_id: The type ID embedded in the CommonType.

        Returns:
            Encoded WireType bytes (outer struct, including terminators).
        """
        common_bytes = self._encode_common_type("", type_id)
        array_bytes = (
            encode_uint(1) + common_bytes                       # delta=1 → field 0 (CommonType)
            + encode_uint(1) + encode_int(elem_type_id)         # delta=1 → field 1 (Elem)
            + encode_uint(1) + encode_int(length)               # delta=1 → field 2 (Len)
            + encode_uint(0)                                    # ArrayWireType terminator
        )
        # WireType field 0 = ArrayT: delta from starting position -1 = 1
        return encode_uint(1) + array_bytes + encode_uint(0)

    def _encode_map_wire_type(
        self, key_type_id: int, elem_type_id: int, type_id: int
    ) -> bytes:
        """Encode a MapWireType as a WireType struct (field 3 = MapT).

        Args:
            key_type_id: Bootstrap type ID for the key type.
            elem_type_id: Bootstrap type ID for the element type.
            type_id: The type ID embedded in the CommonType.

        Returns:
            Encoded WireType bytes (outer struct, including terminators).
        """
        common_bytes = self._encode_common_type("", type_id)
        map_bytes = (
            encode_uint(1) + common_bytes                       # delta=1 → field 0 (CommonType)
            + encode_uint(1) + encode_int(key_type_id)          # delta=1 → field 1 (Key)
            + encode_uint(1) + encode_int(elem_type_id)         # delta=1 → field 2 (Elem)
            + encode_uint(0)                                    # MapWireType terminator
        )
        # WireType field 3 = MapT: delta from starting position -1 = 4
        return encode_uint(4) + map_bytes + encode_uint(0)

    def _encode_gob_encoder_wire_type(
        self, type_name: str, type_id: int, marshaler_type: str = "gob"
    ) -> bytes:
        """Encode a marshaler WireType struct for the given variant.

        The outer WireType struct field positions:
          Field 4 = GobEncoderT      (delta from -1 = 5) for GobEncoder
          Field 5 = BinaryMarshalerT (delta from -1 = 6) for BinaryMarshaler
          Field 6 = TextMarshalerT   (delta from -1 = 7) for TextMarshaler

        Args:
            type_name: The Go type name embedded in the CommonType.
            type_id: The type ID embedded in the CommonType.
            marshaler_type: ``"gob"``, ``"binary"``, or ``"text"``.

        Returns:
            Encoded WireType bytes (outer struct, including terminators).
        """
        common_bytes = self._encode_common_type(type_name, type_id)
        inner_bytes = (
            encode_uint(1) + common_bytes   # delta=1 → field 0 (CommonType)
            + encode_uint(0)                # inner WireType terminator
        )
        # Map marshaler_type to the outer WireType delta (field index + 1, since we start from -1)
        delta = {"gob": 5, "binary": 6, "text": 7}[marshaler_type]
        return encode_uint(delta) + inner_bytes + encode_uint(0)

    def _encode_field_wire_type(self, name: str, type_id: int) -> bytes:
        """Encode a FieldWireType struct (Name string, Id typeId) inline.

        Args:
            name: The field name.
            type_id: The gob type ID of this field's type.

        Returns:
            The encoded FieldWireType bytes including its struct terminator.
        """
        result = encode_uint(1) + encode_string(name)   # delta=1 → field 0 (Name)
        result += encode_uint(1) + encode_int(type_id)  # delta=1 → field 1 (Id)
        result += encode_uint(0)                         # struct terminator
        return result


# ---------------------------------------------------------------------------
# Scalar values, checked against their wire kind
# ---------------------------------------------------------------------------

_INT64_MIN = -(1 << 63)
_INT64_MAX = (1 << 63) - 1
_UINT64_MAX = (1 << 64) - 1

# A struct field a dict or GobStruct does not hold.
_MISSING = object()

_SHORT = reprlib.Repr()
_SHORT.maxstring = 60
_SHORT.maxother = 80


def _short(value: object) -> str:
    """Return a bounded repr of *value*, for an error message."""
    return _SHORT.repr(value)


def _type_name(value: object) -> str:
    return "None" if value is None else repr(type(value).__name__)


def _wrong(kind: str, takes: str, value: object) -> GobEncodeError:
    """The error for a value of the wrong Python type in a slot of Go kind *kind*."""
    return GobEncodeError(f"Go {kind} takes {takes}, got {_type_name(value)}")


def _put_bool(value: Any, out: bytearray) -> None:
    if value is True:
        out += b"\x01"
    elif value is False:
        out += b"\x00"
    else:
        raise _wrong("bool", "a Python bool", value)


def _put_int(value: Any, out: bytearray) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise _wrong("int (int64)", "a Python int", value)
    if not _INT64_MIN <= value <= _INT64_MAX:
        raise GobEncodeError(
            f"Go int (int64) holds {_INT64_MIN} to {_INT64_MAX}, got {_short(value)}"
        )
    out += encode_int(int(value))


def _put_uint(value: Any, out: bytearray) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise _wrong("uint (uint64)", "a Python int", value)
    if not 0 <= value <= _UINT64_MAX:
        raise GobEncodeError(
            f"Go uint (uint64) holds 0 to {_UINT64_MAX}, got {_short(value)}"
        )
    out += encode_uint(int(value))


def _to_float(value: Any, kind: str) -> float:
    """Return int or float *value* as a float, or raise for one too large."""
    try:
        return float(value)
    except OverflowError:
        raise GobEncodeError(
            f"Go {kind} cannot hold the int {_short(value)}: it is too large"
        ) from None


def _put_float(value: Any, out: bytearray) -> None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise _wrong("float64", "a Python float or int", value)
    out += encode_float(_to_float(value, "float64"))


def _put_complex(value: Any, out: bytearray) -> None:
    if isinstance(value, complex):
        out += encode_complex(value)
        return
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise _wrong("complex128", "a Python complex, float or int", value)
    out += encode_complex(complex(_to_float(value, "complex128")))


def _put_string(value: Any, out: bytearray) -> None:
    if not isinstance(value, str):
        raise _wrong("string", "a Python str", value)
    out += encode_string(value)


def _put_bytes(value: Any, out: bytearray) -> None:
    if not isinstance(value, (bytes, bytearray, memoryview)):
        raise _wrong("[]byte", "bytes, bytearray or memoryview", value)
    out += encode_bytes(bytes(value))


_SCALAR_WRITERS: dict[int, Callable[[Any, bytearray], None]] = {
    BOOL: _put_bool,
    INT: _put_int,
    UINT: _put_uint,
    FLOAT: _put_float,
    COMPLEX: _put_complex,
    STRING: _put_string,
    BYTES: _put_bytes,
}


def _infer_scalar(value: object) -> int | None:
    """Return the wire type a scalar Python value encodes as, or ``None``."""
    if isinstance(value, bool):
        return BOOL
    if isinstance(value, UInt):
        return UINT
    if isinstance(value, int):
        return INT
    if isinstance(value, float):
        return FLOAT
    if isinstance(value, complex):
        return COMPLEX
    if isinstance(value, str):
        return STRING
    if isinstance(value, (bytes, bytearray, memoryview)):
        return BYTES
    return None


#: encoding/gob's decoder refuses an interface's concrete type name longer
#: than this many bytes (decode.go), and so does pygob's.
_MAX_INTERFACE_NAME = 1024


def _interface_name(go_name: str) -> bytes:
    """Return *go_name* encoded as gob writes an interface's concrete type name.

    The name is strict UTF-8, as pygob's decoder reads it: unlike a string
    value, it may not carry surrogate escapes for bytes that are not UTF-8.

    Raises:
        GobEncodeError: if it is not valid UTF-8, or is longer than Go's
            decoder accepts.
    """
    try:
        raw = go_name.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise GobEncodeError(
            f"interface type name {_short(go_name)} is not valid UTF-8 "
            f"({exc.reason} at index {exc.start}); pygob's decoder reads names strictly"
        ) from None
    if len(raw) > _MAX_INTERFACE_NAME:
        raise GobEncodeError(
            f"interface type name of {len(raw)} bytes exceeds the "
            f"{_MAX_INTERFACE_NAME}-byte limit Go's decoder accepts"
        )
    return encode_uint(len(raw)) + raw


def _carried_schema(value: object) -> Schema | None:
    """Return the schema a struct value carries, or ``None`` if it carries none.

    A ``GobStruct`` or ``FrozenGobStruct`` carries its ``gob_schema``, and an
    instance of an ``@gobstruct`` class its class's schema.
    """
    if isinstance(value, GobStructBase):
        return value.gob_schema
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        schema = getattr(type(value), "__gob_schema__", None)
        if isinstance(schema, Schema):
            return schema
    return None


# ---------------------------------------------------------------------------
# Where in a value an encode error is
# ---------------------------------------------------------------------------

#: A path longer than this many steps is shown with its middle left out.
_PATH_SHOWN = 24


def _locate(exc: GobEncodeError, step: tuple[Any, ...]) -> None:
    """Note, as *exc* leaves a struct field, element, map entry or interface, where it was.

    The steps collect innermost first, a list append each, and
    :func:`_finish` writes them into the message once, at the top.
    """
    exc.__dict__.setdefault("_pygob_path", []).append(step)


def _finish(exc: GobEncodeError) -> None:
    """Prefix *exc*'s message with the path :func:`_locate` collected, if any."""
    steps = exc.__dict__.pop("_pygob_path", None)
    if not steps:
        return
    steps.reverse()
    if len(steps) > _PATH_SHOWN:
        half = _PATH_SHOWN // 2
        shown = steps[:half] + [("elided", len(steps) - 2 * half)] + steps[-half:]
    else:
        shown = steps
    parts: list[str] = []
    for step in shown:
        kind = step[0]
        if kind == "field":
            parts.append(f".{step[2]}" if parts else f"{step[1] or 'struct'}.{step[2]}")
        elif kind == "index":
            parts.append(f"[{step[1]}]")
        elif kind == "value":
            parts.append(f"[{_short(step[1])}]")
        elif kind == "key":
            parts.append(f" (key {_short(step[1])})")
        elif kind == "iface":
            parts.append(f" ({step[1]})")
        else:
            parts.append(f" ... {step[1]} more steps ...")
    message = exc.args[0] if exc.args else ""
    exc.args = (f"{''.join(parts).lstrip()}: {message}", *exc.args[1:])
