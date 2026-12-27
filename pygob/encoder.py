"""Stream-oriented gob encoder: emits type definitions and values to a binary stream."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any, BinaryIO, Callable

if TYPE_CHECKING:
    from pygob.codecs import Codec

from pygob.codec import (
    encode_bool,
    encode_bytes,
    encode_complex,
    encode_float,
    encode_int,
    encode_string,
    encode_uint,
)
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
    UInt,
    _check_kind,
    _same_wire_type,
)
from pygob.wire import BOOL, BYTES, COMPLEX, FIRST_USER_ID, FLOAT, INT, INTERFACE, STRING, UINT


class Encoder:
    """Stream-oriented gob encoder.

    Writes a sequence of framed messages to *stream*. Type definitions are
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
    """

    def __init__(
        self,
        stream: BinaryIO,
        *,
        codecs: "dict[str, Codec] | None" = None,
    ) -> None:
        self._stream = stream
        # Struct schemas are identified by the definition they produce (see
        # _representative): each schema object maps to one representative,
        # which _schema_registry keys by identity.  The schemas are held
        # here, so their id()s stay theirs.
        self._representatives: dict[int, tuple[Schema, Schema]] = {}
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
        """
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
        if isinstance(value, GobEncoded):
            desc = Marshaler(type_name, value.kind)
            data = value.data
        else:
            desc = Marshaler(type_name, self._marshaler_type_registry.get(type_name, "gob"))
            data = self._marshal(value, desc)
        type_id = self._define(desc)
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
        known = self._representatives.get(id(schema))
        if known is not None:
            return known[1]
        group = self._by_shape.setdefault((schema.name, tuple(schema.fields)), [])
        for rep in group:
            if _same_wire_type(schema, rep, set()):
                break
        else:
            rep = schema
            group.append(schema)
        self._representatives[id(schema)] = (schema, rep)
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

        When *schema* is provided, *value* must be a ``dict`` and is encoded as
        a gob struct using that schema.  The type definition is emitted
        automatically on first use (idempotent across calls).

        Without *schema*, the following types are supported:

        * Scalars: ``bool``, ``UInt``, ``int``, ``float``, ``complex``,
          ``str``, ``bytes`` — singleton-wrapped.
        * ``list`` → gob slice (default) or gob array when *array_length* is
          given.  Element type is inferred from the first element, or may be
          supplied via *elem_type* (required for empty lists).
        * ``tuple`` → gob array of its length, as a decoded array map key is.
        * ``dict`` → gob map.  Key and element types are inferred from the
          first entry, or may be supplied via *key_type* / *elem_type*
          (both required for empty dicts).
        * ``GobStruct`` or ``@gobstruct`` dataclass — struct encoding.
        * ``GobInterface`` — a top-level interface value (type ID 8), as Go's
          ``Encode(&x)`` with ``x`` of type ``any`` writes one.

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
            GobEncodeError: if *value* is not a supported type, mismatches
                schema, or a collection type cannot be inferred.
        """
        if isinstance(value, GobEncoded) and schema is None:
            self.encode_gob_encoded(value, value.type_name)
            return

        if isinstance(value, GobInterface) and schema is None:
            # A top-level interface value, as Go's Encode(&x) with x of type
            # any writes it: interface type ID, singleton marker, the value.
            payload = bytearray(b"\x00")
            self._put_interface(value, payload)
            self._emit_value(INTERFACE, payload)
            return

        if isinstance(value, GobStructBase) and schema is None:
            type_id = self._emit_type_definition(value.gob_schema)
            self._emit_value(type_id, self._encode_struct_payload(value, value.gob_schema))
            return

        # @gobstruct dataclass: schema is stored on the class as __gob_schema__
        if dataclasses.is_dataclass(value) and not isinstance(value, type) and schema is None:
            cls_schema = getattr(type(value), "__gob_schema__", None)
            if cls_schema is not None:
                type_id = self._emit_type_definition(cls_schema)
                self._emit_value(type_id, self._encode_struct_payload(value, cls_schema))
                return

        if schema is not None:
            if not isinstance(value, (dict, GobStructBase)):
                raise GobEncodeError(
                    f"struct encoding requires a dict or GobStruct, got {type(value).__name__!r}"
                )
            type_id = self._emit_type_definition(schema)
            self._emit_value(type_id, self._encode_struct_payload(value, schema))
            return

        # bool must be checked before int (bool is a subclass of int).
        # UInt must be checked before int.
        if isinstance(value, bool):
            self._emit_value(BOOL, b"\x00" + encode_bool(value))
        elif isinstance(value, UInt):
            self._emit_value(UINT, b"\x00" + encode_uint(int(value)))
        elif isinstance(value, int):
            self._emit_value(INT, b"\x00" + encode_int(value))
        elif isinstance(value, float):
            self._emit_value(FLOAT, b"\x00" + encode_float(value))
        elif isinstance(value, complex):
            self._emit_value(COMPLEX, b"\x00" + encode_complex(value))
        elif isinstance(value, str):
            self._emit_value(STRING, b"\x00" + encode_string(value))
        elif isinstance(value, bytes):
            self._emit_value(BYTES, b"\x00" + encode_bytes(value))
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
            payload += encode_uint(len(value))
            for item in value:
                self._put(item, resolved_elem, payload)
            self._emit_value(type_id, payload)
        elif isinstance(value, dict):
            first_key = next(iter(value), None)
            resolved_key = key_type if key_type is not None else (
                self._infer_field_desc(first_key) if value else None
            )
            resolved_elem_d = elem_type if elem_type is not None else (
                self._infer_field_desc(value[first_key]) if value else None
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
            payload += encode_uint(len(value))
            for k, v in value.items():
                self._put(k, resolved_key, payload)
                self._put(v, resolved_elem_d, payload)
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
        can write to it, and an array or a struct is always sent.

        Args:
            value: The field value to check.
            field_desc: A field type descriptor.

        Returns:
            True if the field should be omitted from the encoded output.
        """
        if value is None:
            return True
        if isinstance(field_desc, SliceOf):
            return isinstance(value, (list, tuple)) and not value
        if isinstance(field_desc, (Schema, MapOf, ArrayOf, Marshaler)):
            return False
        if isinstance(field_desc, SemanticType):
            return bool(value == field_desc.zero)
        if field_desc == BOOL:
            return bool(value == False)  # noqa: E712 — intentional loose check
        if field_desc in (INT, UINT):
            return bool(value == 0)
        if field_desc == FLOAT:
            return bool(value == 0.0)
        if field_desc == STRING:
            return bool(value == "")
        if field_desc == BYTES:
            return bool(value == b"")
        if field_desc == COMPLEX:
            return bool(value == 0j)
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
        if isinstance(field_desc, Schema):
            if not isinstance(value, (dict, GobStructBase)) and not (
                dataclasses.is_dataclass(value) and not isinstance(value, type)
            ):
                raise GobEncodeError(
                    f"struct field {field_desc.name!r} requires a dict, GobStruct, or "
                    f"@gobstruct dataclass, got {type(value).__name__!r}"
                )
            self._put_struct(value, field_desc, out)
            return
        if isinstance(field_desc, SliceOf):
            if not isinstance(value, (list, tuple)):
                raise GobEncodeError(
                    f"slice field requires a list or tuple, got {type(value).__name__!r}"
                )
            elem_type = field_desc.elem_type
            out += encode_uint(len(value))
            for item in value:
                self._put(item, elem_type, out)
            return
        if isinstance(field_desc, ArrayOf):
            if not isinstance(value, (list, tuple)):
                raise GobEncodeError(
                    f"array field requires a list or tuple, got {type(value).__name__!r}"
                )
            if len(value) != field_desc.length:
                raise GobEncodeError(
                    f"array of length {field_desc.length} needs exactly "
                    f"{field_desc.length} elements, got {len(value)}"
                )
            elem_type = field_desc.elem_type
            out += encode_uint(len(value))
            for item in value:
                self._put(item, elem_type, out)
            return
        if isinstance(field_desc, MapOf):
            if not isinstance(value, dict):
                raise GobEncodeError(
                    f"map field requires a dict, got {type(value).__name__!r}"
                )
            key_type, val_type = field_desc.key_type, field_desc.val_type
            out += encode_uint(len(value))
            for k, v in value.items():
                self._put(k, key_type, out)
                self._put(v, val_type, out)
            return
        if isinstance(field_desc, Marshaler):
            out += encode_bytes(self._marshal(value, field_desc))
            return
        if field_desc == INTERFACE:
            self._put_interface(value, out)
            return
        if field_desc == BOOL:
            if not isinstance(value, (bool, int)):
                raise GobEncodeError(
                    f"bool field requires a bool or int value, got {type(value).__name__!r}"
                )
            out += encode_bool(bool(value))
            return
        if field_desc == INT:
            if not isinstance(value, int):
                raise GobEncodeError(
                    f"int field requires an int value, got {type(value).__name__!r}"
                )
            out += encode_int(int(value))
            return
        if field_desc == UINT:
            if not isinstance(value, int):
                raise GobEncodeError(
                    f"uint field requires an int value, got {type(value).__name__!r}"
                )
            if value < 0:
                raise GobEncodeError(
                    f"uint field requires a non-negative value, got {value!r}"
                )
            out += encode_uint(int(value))
            return
        if field_desc == FLOAT:
            if not isinstance(value, (int, float)):
                raise GobEncodeError(
                    f"float field requires a numeric value, got {type(value).__name__!r}"
                )
            out += encode_float(float(value))
            return
        if field_desc == STRING:
            if not isinstance(value, str):
                raise GobEncodeError(
                    f"string field requires a str value, got {type(value).__name__!r}"
                )
            out += encode_string(value)
            return
        if field_desc == BYTES:
            if not isinstance(value, (bytes, bytearray)):
                raise GobEncodeError(
                    f"bytes field requires a bytes value, got {type(value).__name__!r}"
                )
            out += encode_bytes(bytes(value))
            return
        if field_desc == COMPLEX:
            if not isinstance(value, (int, float, complex)):
                raise GobEncodeError(
                    f"complex field requires a numeric value, got {type(value).__name__!r}"
                )
            out += encode_complex(complex(value))
            return
        if isinstance(field_desc, SemanticType):
            try:
                wire_value = field_desc.encode(value)
            except Exception as exc:
                raise GobEncodeError(
                    f"SemanticType encode failed for value {value!r}: {exc}"
                ) from exc
            self._put(wire_value, field_desc.wire_type, out)
            return
        raise GobEncodeError(f"unsupported field type descriptor: {field_desc!r}")

    def _encode_struct_payload(self, value: Any, schema: Schema) -> bytes:
        """Return a struct value's field sequence; see :meth:`_put_struct`."""
        out = bytearray()
        self._put_struct(value, schema, out)
        return bytes(out)

    def _put_struct(self, value: Any, schema: Schema, out: bytearray) -> None:
        """Append a struct value, as a delta-encoded field sequence, to *out*.

        Fields with zero values are omitted.  The sequence is terminated with
        a single ``0x00`` byte per the gob struct encoding protocol.

        Args:
            value: A dict, ``GobStruct``, or ``@gobstruct`` dataclass.
            schema: The Schema describing the struct's fields and types.
            out: The buffer to append to.
        """
        prev_field = -1
        for field_index, (field_name, field_desc) in enumerate(schema.fields.items()):
            field_value = value.get(field_name) if isinstance(value, dict) else getattr(value, field_name, None)
            if self._is_zero_value(field_value, field_desc):
                continue
            out += encode_uint(field_index - prev_field)
            self._put(field_value, field_desc, out)
            prev_field = field_index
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
        name :meth:`register` gave its schema's name, and the schema's bare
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
            concrete_type_id = self._define(desc)
            if isinstance(desc, Schema):
                self._put(value.value, desc, body)
            else:
                # As at the top level, a value that is not a struct is sent as
                # a singleton: field delta 0, then the value, zero or not.
                body += b"\x00"
                self._put(value.value, desc, body)
        else:
            carried = None
            if isinstance(value, GobStructBase):
                schema = value.gob_schema
                carried = value.go_name
            elif dataclasses.is_dataclass(value) and not isinstance(value, type):
                cls_schema = getattr(type(value), "__gob_schema__", None)
                if cls_schema is None:
                    raise GobEncodeError(
                        "@gobstruct dataclass has no __gob_schema__; use the @gobstruct decorator"
                    )
                schema = cls_schema
            else:
                raise GobEncodeError(
                    f"interface value must be a GobInterface, a GobStruct or a @gobstruct "
                    f"dataclass, got {type(value).__name__!r}; wrap it with its Go type, "
                    f"such as GobInterface('int', GOB_INT, 42)"
                )

            go_name = carried or ""
            if not go_name:
                go_name = self._interface_registry.get(
                    id(self._representative(schema)), schema.name
                )
            if not go_name:
                raise GobEncodeError(
                    "a struct with no type name cannot go in an interface; wrap it "
                    "with the name Go registered, such as "
                    "GobInterface('main.Point', schema, value)"
                )
            concrete_type_id = self._emit_type_definition(schema)
            self._put_struct(value, schema, body)
        out += encode_string(go_name)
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
        if isinstance(value, bytes):
            return BYTES
        raise GobEncodeError(
            f"cannot infer gob type for {type(value).__name__!r}; "
            "pass elem_type= or key_type= explicitly"
        )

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
        if isinstance(value, GobStructBase):
            return value.gob_schema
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
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            cls_schema = getattr(type(value), "__gob_schema__", None)
            if isinstance(cls_schema, Schema):
                return cls_schema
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
        return self._infer_field_desc(value[0])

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
