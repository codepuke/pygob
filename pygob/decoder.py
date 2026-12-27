"""Stream-oriented gob decoder: reads type definitions and values from a binary stream."""

from __future__ import annotations

import math
import sys
from typing import TYPE_CHECKING, Any, Callable, cast

if TYPE_CHECKING:
    from pygob.codecs import Codec

from pygob.codec import BufferReader, _utf8
from pygob.exceptions import EndOfStreamError, GobDecodeError
from pygob.codecs import Unrepresentable, _check_codec, _check_codec_function
from pygob.types import (
    ArrayOf,
    FieldType,
    FrozenGobStruct,
    FrozenMap,
    GobEncoded,
    GobInterface,
    GobStruct,
    GobStructBase,
    MapOf,
    Marshaler,
    Schema,
    SliceOf,
    SupportsRead,
    _check_kind,
)
from pygob.wire import (
    ARRAY_TYPE,
    BOOL,
    BYTES,
    COMMON_TYPE,
    COMPLEX,
    FIELD_TYPE,
    FIELD_TYPE_SLICE,
    FLOAT,
    INT,
    INTERFACE,
    MAP_TYPE,
    MAX_TYPE_ID,
    SLICE_TYPE,
    STRING,
    STRUCT_TYPE,
    UINT,
    WIRE_TYPE,
    StructWireType,
    WireType,
    decode_wire_type,
)

#: Message bodies must be shorter than this many bytes.  encoding/gob's own
#: cap is 8 GiB on 64-bit platforms (1 GiB on 32-bit); pygob, like the other
#: ports, stops at 1 GiB.
MAX_MESSAGE_SIZE = 1 << 30

#: Default limit on how deeply values may nest (see ``Decoder(max_depth=...)``).
DEFAULT_MAX_DEPTH = 10_000

#: The zero-value budget.  Every struct value the decoder builds holds a zero
#: value for each field its type declares, sent or not, as in Go.  A stream
#: can declare a struct of many fields and then send many values that set
#: none of them, a byte or two each, so the work done is bounded by a budget
#: of field slots: it starts at ZERO_BUDGET_START, every message read adds
#: ``zero_value_budget`` (DEFAULT_ZERO_VALUE_BUDGET unless the Decoder is told
#: otherwise) per byte of its body, and every struct value decoded spends its
#: declared field count.
ZERO_BUDGET_START = 1 << 20
DEFAULT_ZERO_VALUE_BUDGET = 64

# The lowest type ID a stream may define; IDs below it are gob's own.
_FIRST_DEFINABLE_ID = 64

# encoding/gob rejects interface type names longer than this.
_MAX_INTERFACE_NAME = 1024

# A map with more than this many distinct keys sharing one Python hash is
# refused (hash flooding).  Python's hashes of ints, floats, complexes, tuples
# of them and UUIDs are not randomized, so a stream could pick keys that all
# collide and make building the dict quadratic.  Legitimate data has no
# plausible route to 65 equal full hashes.
_FLOOD_LIMIT = 64

# An int's hash is the int itself below this (but -1, whose hash is -2's).
_HASH_MODULUS = sys.hash_info.modulus

# Message bodies are read in chunks of this size, so a forged length costs at
# most one chunk of memory beyond the bytes the stream really holds.
_READ_CHUNK = 1 << 20

#: The values ``Decoder(string_errors=...)`` accepts.
STRING_ERRORS = ("strict", "replace", "surrogateescape")


def _check_max_depth(depth: Any) -> int:
    """Return *depth* if it is a valid ``max_depth``, else raise."""
    if isinstance(depth, bool) or not isinstance(depth, int):
        raise TypeError(f"max_depth must be an int, got {type(depth).__name__}")
    if depth < 1:
        raise ValueError(f"max_depth must be 1 or more, got {depth!r}")
    return depth


def _check_zero_value_budget(rate: Any) -> float:
    """Return *rate* if it is a valid ``zero_value_budget``, else raise."""
    if isinstance(rate, bool) or not isinstance(rate, (int, float)):
        raise TypeError(
            f"zero_value_budget must be a number, got {type(rate).__name__}"
        )
    if math.isnan(rate) or rate < 0:
        raise ValueError(
            f"zero_value_budget must be 0 or more (math.inf turns the check off), got {rate!r}"
        )
    return rate


def _read_string_strict(cur: BufferReader) -> str:
    """Read a gob string that must be valid UTF-8."""
    raw = cur.read_raw(cur.read_uint())
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GobDecodeError(
            f"string is not valid UTF-8 ({exc.reason} at byte {exc.start} of {len(raw)}); "
            "a Go string may hold any bytes: pass string_errors='surrogateescape' "
            "(lossless) or 'replace' to the Decoder or decode() to accept it"
        ) from None


# Readers for the predefined scalar types, called with the message cursor.
_SCALAR_READERS: dict[int, Callable[[BufferReader], Any]] = {
    BOOL: BufferReader.read_bool,
    INT: BufferReader.read_int,
    UINT: BufferReader.read_uint,
    FLOAT: BufferReader.read_float,
    BYTES: BufferReader.read_bytes_value,
    STRING: _read_string_strict,
    COMPLEX: BufferReader.read_complex,
}


class Decoder:
    """Stream-oriented gob decoder.

    Reads a sequence of framed messages from *stream*, which may be anything
    with a ``read(n)`` method that returns ``bytes``: a file opened ``"rb"``,
    a ``gzip`` or ``zipfile`` member, a pipe, a ``BytesIO``.  Each message is
    either a type definition (which extends the internal type registry) or a
    value (which can be decoded once the type is known).

    Usage::

        with open("data.gob", "rb") as f:
            dec = Decoder(f)
            value = dec.decode()

        # With built-in codecs for common Go types (time.Time, UUID):
        import pygob
        with open("data.gob", "rb") as f:
            dec = pygob.Decoder(f, codecs=pygob.DEFAULT_CODECS)
            when = dec.decode()   # a datetime

    *max_depth* bounds how deeply values may nest (structs, slices, arrays,
    maps and interfaces each count one level).  A self-referential type lets a
    stream nest once per byte, so a deeper value raises ``GobDecodeError``,
    as does one deeper than Python's recursion limit allows.  It must be an
    ``int`` of 1 or more: anything else (a ``bool`` included) is a
    ``TypeError``, and 0 or less a ``ValueError``.

    *string_errors* says what to do with a Go string that is not valid UTF-8,
    which Go allows: ``"strict"`` (the default) raises ``GobDecodeError``;
    ``"surrogateescape"`` keeps every byte, as Python's ``os.fsdecode`` does,
    so the string re-encodes to the same bytes; ``"replace"`` puts U+FFFD in
    place of each invalid sequence, losing the bytes.

    *zero_value_budget* bounds the zero values a stream can make the decoder
    build without paying for them in bytes.  A struct value holds a zero for
    every field its type declares, sent or not, as in Go, so each struct
    value spends its declared field count from a budget that starts at 1 Mi
    (1,048,576) and earns *zero_value_budget* slots for every byte of every
    message body read.  The default, 64, refuses only streams whose struct
    values average less than one byte per 64 declared fields beyond the first
    1 Mi.  ``0`` leaves the 1 Mi floor alone, and ``math.inf`` turns the check
    off.  A negative value or NaN raises ``ValueError``.

    *wrap_interfaces*, when true, decodes every interface value that is not
    nil to a :class:`GobInterface` holding the name its Go type was
    registered under, as the stream sends it, the field type descriptor of
    its concrete type, and the value decoded as usual: in a field, an
    element, a map key or value, nested at any depth, and at the top level.
    Such a value re-encodes into an interface under the same name, whatever
    it holds.  A nil interface is still ``None``.  By default (``False``) an
    interface value decodes to the value it holds, and only a struct keeps
    its name, as ``go_name``; a struct inside a ``GobInterface`` keeps its
    ``go_name`` too.
    """

    def __init__(
        self,
        stream: SupportsRead,
        *,
        codecs: "dict[str, Codec] | None" = None,
        max_depth: int = DEFAULT_MAX_DEPTH,
        string_errors: str = "strict",
        zero_value_budget: float = DEFAULT_ZERO_VALUE_BUDGET,
        wrap_interfaces: bool = False,
    ) -> None:
        if string_errors not in STRING_ERRORS:
            raise ValueError(
                f"string_errors must be 'strict', 'replace' or 'surrogateescape', "
                f"got {string_errors!r}"
            )
        _check_max_depth(max_depth)
        _check_zero_value_budget(zero_value_budget)
        self._stream = stream
        self._scalar_readers = dict(_SCALAR_READERS)
        if string_errors != "strict":
            self._scalar_readers[STRING] = lambda cur: cur.read_raw(cur.read_uint()).decode(
                "utf-8", string_errors
            )
        # Bootstrap type IDs predefined by the gob protocol.  We store None
        # for them because they are handled by the scalar decode paths rather
        # than via WireType objects.
        self._type_registry: dict[int, WireType | None] = {
            BOOL: None,
            INT: None,
            UINT: None,
            FLOAT: None,
            BYTES: None,
            STRING: None,
            COMPLEX: None,
            INTERFACE: None,
            WIRE_TYPE: None,
            ARRAY_TYPE: None,
            COMMON_TYPE: None,
            SLICE_TYPE: None,
            STRUCT_TYPE: None,
            FIELD_TYPE: None,
            FIELD_TYPE_SLICE: None,
            MAP_TYPE: None,
        }
        # Name→(kind, decode_fn) for GobEncoder/BinaryMarshaler/TextMarshaler types.
        self._codec_registry: dict[str, tuple[str, Callable[[bytes], Any]]] = {}
        if codecs:
            for type_name, codec in codecs.items():
                codec = _check_codec(type_name, codec)
                self.register_codec(type_name, codec.decode, codec.marshaler_type)
        # Field type descriptors, built once per type ID (see _describe): the
        # schemas decoded structs carry, and their fields' descriptors.
        self._descriptors: dict[int, FieldType] = {}
        # While _describe builds descriptors: the type IDs it has cached, to
        # forget if the build fails part way.
        self._building: list[int] | None = None
        # Zero-value templates for decoded structs, built once per struct type
        # ID: the immutable zeros, and the fields that need a fresh [] or {}.
        self._templates: dict[int, tuple[dict[str, Any], list[tuple[str, type]]]] = {}
        # The zero-value budget (see ZERO_BUDGET_START): the field slots struct
        # values may still fill, and the slots each message byte earns.  An
        # unlimited rate is None, and then nothing is counted at all.
        self._zero_budget: float = ZERO_BUDGET_START
        self._zero_rate: float | None = (
            None if math.isinf(zero_value_budget) else zero_value_budget
        )
        # The message being decoded.  A value that holds an interface can
        # continue into later messages, so this is shared, not per message.
        self._cur = BufferReader()
        self._max_depth = max_depth
        self._wrap_interfaces = wrap_interfaces
        self._depth = 0
        # Above zero while a map key is decoded: composites decode hashable.
        self._in_key = 0
        # The framing error that made the stream unusable, if one has.
        self._broken: GobDecodeError | None = None

    def register_codec(
        self,
        type_name: str,
        decode_fn: Callable[[bytes], Any],
        marshaler_type: str = "gob",
    ) -> None:
        """Register a custom decoder for a GobEncoder, BinaryMarshaler, or TextMarshaler type.

        When the decoder meets a marshaler value whose Go type name is
        *type_name* and whose kind is *marshaler_type*, it calls
        *decode_fn(data)* instead of returning a raw ``GobEncoded``.  A value
        of another kind stays a ``GobEncoded``: the kind says which Go method
        wrote the bytes, so a decoder for one kind's bytes need not understand
        another's.

        Args:
            type_name: The unqualified Go type name as it appears on the wire
                (e.g. ``"Time"``).
            decode_fn: A callable ``(bytes) -> Any`` that decodes the marshaled
                bytes.  If it raises :class:`~pygob.codecs.Unrepresentable`,
                the decoder returns the ``GobEncoded`` instead; any other
                exception it raises, pygob's own included, surfaces as
                ``GobDecodeError`` naming the type and the field, with the
                exception as its ``__cause__``.
            marshaler_type: The Go interface that wrote the bytes: ``"gob"``
                (GobEncoder, the default), ``"binary"`` (BinaryMarshaler) or
                ``"text"`` (TextMarshaler), as for ``Encoder.register_codec``.

        Raises:
            ValueError: if *marshaler_type* is not one of the three.
            TypeError: if *decode_fn* is not a function: a class such as
                ``TimeCodec`` (pass ``TimeCodec.decode``) or a ``Codec``
                (pass it to ``codecs=``).
        """
        _check_codec_function(decode_fn, "decode")
        self._codec_registry[type_name] = (_check_kind(marshaler_type), decode_fn)

    def _apply_codec(self, wt: WireType, data: bytes) -> Any:
        """Return the value of a marshaler type: its codec's result, or the ``GobEncoded``."""
        type_name = wt.common.name
        kind = _marshaler_kind(wt)
        entry = self._codec_registry.get(type_name)
        if entry is None or entry[0] != kind:
            return GobEncoded(type_name, data, kind)
        decode_fn = entry[1]
        try:
            return decode_fn(data)
        except Unrepresentable:
            return GobEncoded(type_name, data, kind)
        except Exception as exc:
            # pygob's own errors too: an EndOfStreamError from a codec that
            # decodes a nested payload must not end the caller's stream.
            raise _CodecFailure(
                f"codec for {type_name!r} rejected its data: {type(exc).__name__}: {exc}"
            ) from exc

    # -----------------------------------------------------------------------
    # Message framing
    # -----------------------------------------------------------------------

    def _read_message_body(self) -> bytes | None:
        """Read one framed message from the stream and return its body.

        The gob stream format is ``(byteCount message)*``.  Returns ``None``
        when the stream ends before the first byte of the count: the only
        place a stream can end cleanly.

        Raises:
            GobDecodeError: on a malformed or oversized count, or a stream that
                ends inside the count or the body.  Those are framing errors,
                which leave no way to find the next message, so they are fatal
                (see :meth:`_framing_error`).
        """
        head = self._read_upto(1)
        if not head:
            return None
        b = head[0]
        if b < 128:
            count = b
        else:
            n = 256 - b
            if n > 8:
                raise self._framing_error(f"invalid message length: byte count {n} exceeds 8")
            rest = self._read_upto(n)
            if len(rest) < n:
                raise self._framing_error("unexpected EOF inside a message length")
            count = int.from_bytes(rest, "big")
        if count == 0:
            raise GobDecodeError("empty message")
        if count >= MAX_MESSAGE_SIZE:
            raise self._framing_error(
                f"message length {count} exceeds the limit of {MAX_MESSAGE_SIZE} bytes"
            )
        body = self._read_upto(count)
        if len(body) < count:
            raise self._framing_error(
                f"unexpected EOF: message of {count} bytes ends after {len(body)}"
            )
        if self._zero_rate is not None:
            self._zero_budget += self._zero_rate * count
        return body

    def _framing_error(self, message: str) -> GobDecodeError:
        """Return the error for a broken frame, and keep it: the stream is unusable.

        After a corrupt length or a stream cut inside a message, the decoder
        cannot tell where the next message starts; Go reads on from the wrong
        place and decodes garbage.  So every later :meth:`decode` raises,
        naming this error, rather than guess or report a clean end.
        """
        self._broken = GobDecodeError(message)
        return self._broken

    def _read_upto(self, n: int) -> bytes:
        """Read *n* bytes from the stream, or fewer if it ends first.

        Reads in bounded chunks, so memory grows with the bytes that actually
        arrive rather than with *n*, which comes from the stream.
        """
        if n <= _READ_CHUNK:
            data = self._stream.read(n)
            if not data or len(data) == n:
                return data or b""
            parts = [data]
            got = len(data)
        else:
            parts = []
            got = 0
        while got < n:
            chunk = self._stream.read(min(n - got, _READ_CHUNK))
            if not chunk:
                break
            parts.append(chunk)
            got += len(chunk)
        return b"".join(parts)

    def _read_message(self) -> tuple[int, bytes]:
        """Read one framed message and split it into its type ID and payload.

        Each message begins with a signed integer type-id:

        * Negative type-id → type definition (the actual id is ``-type_id``).
        * Positive type-id → value of that type.

        Returns:
            A ``(type_id, payload)`` tuple where *type_id* is the signed
            integer read from the message header and *payload* is the
            remaining bytes of the message (the wireType or encoded value).

        Raises:
            EndOfStreamError: if the stream has no more messages.
            GobDecodeError: on truncated or malformed input.
        """
        body = self._read_message_body()
        if body is None:
            raise EndOfStreamError("end of gob stream")
        cur = BufferReader(body)
        type_id = self._read_type_id(cur)
        return type_id, cur.read_raw(cur.remaining())

    def _process_type_definition(self, type_id: int, payload: bytes) -> None:
        """Decode a wireType from *payload* and register it under *type_id*.

        Args:
            type_id: The positive type identifier assigned to this type
                (i.e. ``-raw_type_id`` where ``raw_type_id`` is the negative
                value read from the stream header).
            payload: The bytes of the wireType struct encoding.

        Raises:
            GobDecodeError: if *payload* is not exactly one wireType, or
                *type_id* is reserved or already defined.
        """
        cur = BufferReader(payload)
        self._define_type(type_id, cur)
        if cur.remaining():
            raise GobDecodeError("extra data in message after type definition")

    @staticmethod
    def _read_type_id(cur: BufferReader) -> int:
        """Read a signed type ID: negative for a definition, otherwise a value's type."""
        type_id = cur.read_int()
        if not -MAX_TYPE_ID <= type_id <= MAX_TYPE_ID:
            raise GobDecodeError(f"type id {type_id} out of range")
        return type_id

    def _define_type(self, type_id: int, cur: BufferReader) -> None:
        """Decode the wireType at *cur* and register it under *type_id*."""
        if type_id < _FIRST_DEFINABLE_ID:
            raise GobDecodeError(f"type definition for reserved type id {type_id}")
        if type_id in self._type_registry:
            raise GobDecodeError(f"duplicate definition of type id {type_id}")
        self._type_registry[type_id] = decode_wire_type(cur)

    def _decode_type_sequence(self, cur: BufferReader, *, in_interface: bool) -> int:
        """Read the type definitions ahead of a value; return the value's type ID.

        This is gob's TypeSequence.  When the current message runs out, the
        sequence continues in the next one: the encoder ends a top-level
        message after each type definition it sends, so the definitions an
        interface value needs arrive as messages of their own and the value
        resumes in a continuation message.  Inside another interface's value
        the definitions are written inline instead, each followed by the
        length prefix of the next chunk of that value, which is skipped.

        Raises:
            EndOfStreamError: at the start of a top-level value, if the stream
                has ended cleanly.
            GobDecodeError: if the stream ends anywhere else, or a definition
                is malformed.
        """
        first = True
        while True:
            if not cur.remaining():
                body = self._read_message_body()
                if body is None:
                    if first and not in_interface:
                        raise EndOfStreamError("end of gob stream")
                    raise GobDecodeError(
                        "unexpected EOF: the stream ends before the value its "
                        "type definitions announce"
                    )
                cur.reset(body)
            type_id = self._read_type_id(cur)
            if type_id >= 0:
                return type_id
            self._define_type(-type_id, cur)
            if cur.remaining():
                if not in_interface:
                    raise GobDecodeError("extra data in message after type definition")
                cur.read_uint()  # length of the next chunk; it carries no information
            first = False

    # -----------------------------------------------------------------------
    # Values
    # -----------------------------------------------------------------------

    def decode(self) -> Any:
        """Decode the next value from the stream.

        Reads framed messages until a value message is encountered, processing
        any interleaved type definitions.  Returns the decoded Python value.

        Raises:
            EndOfStreamError: if the stream ended cleanly, where the next
                value would have begun.  It is a ``GobDecodeError`` subclass.
            GobDecodeError: if the stream is truncated or malformed, a type is
                unknown, or the value nests too deeply.  An error inside a
                well-framed message spoils only its value, and the next call
                reads on.  A framing error (a message length longer than 8
                bytes or at the size limit, or a stream that ends inside a
                length or a message) is fatal: every later call raises
                ``GobDecodeError`` naming it, never ``EndOfStreamError``.
        """
        if self._broken is not None:
            raise GobDecodeError(
                f"gob stream unusable after an earlier framing error: {self._broken}"
            ) from self._broken
        # Like encoding/gob, drop whatever a failed decode left unread.
        self._cur.reset(b"")
        self._depth = 0
        self._in_key = 0
        try:
            type_id = self._decode_type_sequence(self._cur, in_interface=False)
            return self._decode_value(type_id, self._cur)
        except _CodecFailure as exc:  # a top-level marshaler value: no field to name
            raise GobDecodeError(str(exc)) from exc.__cause__
        except RecursionError:
            raise GobDecodeError(
                "value nests deeper than Python's recursion limit "
                f"({sys.getrecursionlimit()}) allows"
            ) from None

    def _decode_value(self, type_id: int, cur: BufferReader) -> Any:
        """Decode a value as it follows its type ID in a message.

        That is how a top-level value and an interface's concrete value are
        both sent: a struct as its fields, anything else as a single field
        with delta 0 (the singleton marker).
        """
        if type_id not in _SCALAR_READERS and type_id != INTERFACE:
            if self._wire_type(type_id).struct_t is not None:
                return self._decode_typed(type_id, cur)
        if cur.read_uint() != 0:
            raise GobDecodeError(
                f"value of type_id {type_id} is missing its 0x00 singleton marker"
            )
        return self._decode_typed(type_id, cur)

    def _wire_type(self, type_id: int) -> WireType:
        """Return the definition of user type *type_id*."""
        wt = self._type_registry.get(type_id)
        if wt is None:
            raise GobDecodeError(f"unknown type_id {type_id}")
        return wt

    def _decode_typed(self, type_id: int, cur: BufferReader) -> Any:
        """Decode one value of *type_id* in place: a field, an element, a map key or value."""
        read_scalar = self._scalar_readers.get(type_id)
        if read_scalar is not None:
            return read_scalar(cur)
        wt = None if type_id == INTERFACE else self._wire_type(type_id)
        if wt is not None and _marshaler_kind(wt):
            return self._apply_codec(wt, cur.read_bytes_value())

        if self._depth >= self._max_depth:
            raise GobDecodeError(f"value nests deeper than max_depth ({self._max_depth})")
        self._depth += 1
        try:
            if wt is None:
                return self._decode_interface(cur)
            if wt.struct_t is not None:
                return self._decode_struct(type_id, wt.struct_t, cur)
            if wt.array_t is not None:
                count = cur.read_uint()
                if count != wt.array_t.len:
                    raise GobDecodeError(
                        f"array of type_id {type_id} has {count} elements, "
                        f"its type says {wt.array_t.len}"
                    )
                items = self._decode_list(wt.array_t.elem, count, cur)
                return tuple(items) if self._in_key else items
            # In a map key, a slice or a map can only be what a pointer field
            # holds (Go cannot compare slices or maps): a tuple and a
            # FrozenMap, which hash.
            if wt.slice_t is not None:
                items = self._decode_list(wt.slice_t.elem, cur.read_uint(), cur)
                return tuple(items) if self._in_key else items
            assert wt.map_t is not None  # decode_wire_type guarantees one variant
            entries = self._decode_map(wt.map_t.key, wt.map_t.elem, cur)
            return FrozenMap._of(entries) if self._in_key else entries
        finally:
            self._depth -= 1

    def _decode_struct(
        self, type_id: int, struct_t: StructWireType, cur: BufferReader
    ) -> GobStructBase:
        """Decode a struct value, building a GobStruct.

        Reads delta-encoded field numbers until a zero delta terminates the
        struct.  Fields not present in the stream get Python zero values,
        copied from the type's template; each costs a slot of the zero-value
        budget (see ``ZERO_BUDGET_START``) unless that is unlimited.
        """
        fields = struct_t.fields
        if self._zero_rate is not None:
            self._zero_budget -= len(fields)
            if self._zero_budget < 0:
                raise GobDecodeError(
                    f"zero-value budget exhausted by struct {struct_t.common.name!r} "
                    f"({len(fields)} fields): the stream's struct values declare more "
                    f"fields than {ZERO_BUDGET_START:,} plus {self._zero_rate:g} per "
                    "byte read allow; pass a larger zero_value_budget to Decoder or "
                    "decode() to accept it, or math.inf to turn the check off"
                )
        template = self._templates.get(type_id)
        if template is None:
            template = self._struct_template(type_id, struct_t)
        zeros, mutable = template
        values = dict(zeros)
        if not self._in_key:
            # In a map key a slice or map field can only be a pointer (Go
            # cannot compare slices or maps), so one that was not sent is a
            # nil pointer, and stays None, which hashes.
            for name, factory in mutable:
                values[name] = factory()
        field_num = -1
        # Like encoding/gob, take the end of the message as the end of the
        # struct; every encoder writes the 0 terminator anyway.
        try:
            while cur.remaining():
                delta = cur.read_uint()
                if delta == 0:
                    break
                field_num += delta
                if field_num >= len(fields):
                    raise GobDecodeError(
                        f"field index {field_num} out of range for struct "
                        f"{struct_t.common.name!r} ({len(fields)} fields)"
                    )
                field = fields[field_num]
                values[field.name] = self._decode_typed(field.id, cur)
        except _CodecFailure as exc:
            # Name the field, once: the error is a plain GobDecodeError now.
            raise GobDecodeError(
                f"struct {struct_t.common.name!r} field {fields[field_num].name!r}: {exc}"
            ) from exc.__cause__
        schema = self._struct_schema(type_id, struct_t)
        if self._in_key:
            return FrozenGobStruct._of(struct_t.common.name, schema, values)
        return GobStruct._of(struct_t.common.name, schema, values)

    def _decode_interface(self, cur: BufferReader) -> Any:
        """Decode an interface value in place.

        On the wire: the concrete type's registered name (empty for a nil
        interface), the type definitions it needs that the stream has not
        sent (see :meth:`_decode_type_sequence`), the concrete type ID, the
        value's byte count, then the value itself.

        The byte count is advisory: when the value holds an interface of its
        own whose type is new, that type's definition splits the value into
        chunks and the count covers only the first.  So the value is decoded
        in place on the shared cursor, as encoding/gob does, and the cursor
        may finish in a later message than it started in.

        A struct value keeps the name its Go type is registered under (the
        ``gob.Register`` name, such as ``main.Point``) as its ``go_name``, so
        that it can go back into an interface under the same name.  Like a
        type definition's name, it must be valid UTF-8.  With
        ``wrap_interfaces``, every value comes back in a :class:`GobInterface`
        holding that name and its concrete type's descriptor.

        Returns:
            The decoded concrete Python value, its ``GobInterface`` with
            ``wrap_interfaces``, or ``None`` for a nil interface.
        """
        name_len = cur.read_uint()
        if name_len == 0:
            return None
        if name_len > _MAX_INTERFACE_NAME:
            raise GobDecodeError(
                f"interface type name of {name_len} bytes exceeds {_MAX_INTERFACE_NAME}"
            )
        go_name = _utf8(cur.read_raw(name_len), "interface type name")
        concrete_id = self._decode_type_sequence(cur, in_interface=True)
        if concrete_id == INTERFACE:
            # Every type Go registers is concrete, so Go refuses this too.
            raise GobDecodeError(
                f"interface value {go_name!r} has an interface as its concrete type"
            )
        cur.read_uint()  # the value's byte count, ignored as explained above
        value = self._decode_value(concrete_id, cur)
        wt = self._type_registry.get(concrete_id)
        if wt is not None and wt.struct_t is not None and isinstance(value, GobStructBase):
            # A struct value is built afresh for each decode, so nothing else
            # holds it yet; a frozen one hashes without its go_name.
            object.__setattr__(value, "go_name", go_name)
        if self._wrap_interfaces:
            return GobInterface(go_name, self._describe(concrete_id), value)
        return value

    def _decode_list(self, elem_type_id: int, count: int, cur: BufferReader) -> list[Any]:
        """Decode *count* elements of *elem_type_id* into a list.

        The list grows as elements arrive, because *count* comes from the
        stream.  No element begins at the end of a message, so running out
        there means the count is wrong.
        """
        result: list[Any] = []
        append = result.append
        for _ in range(count):
            if not cur.remaining():
                raise GobDecodeError(
                    f"unexpected end of message: {count} elements announced, "
                    f"{len(result)} present"
                )
            append(self._decode_typed(elem_type_id, cur))
        return result

    def _decode_map(
        self, key_type_id: int, elem_type_id: int, cur: BufferReader
    ) -> dict[Any, Any]:
        """Decode a map: a uint count, then that many (key, value) pairs.

        A key is decoded in hashable form, as a Python ``dict`` requires: a
        struct as a :class:`FrozenGobStruct`, an array or a slice as a
        ``tuple`` and a map as a :class:`FrozenMap`, at any depth, inside an
        interface key too.  (A Go key holds a slice or a map only through a
        pointer field.)

        Go's keys are distinct, so if two of them decode to equal Python
        values (``int(1)`` and ``int64(1)`` in an interface, one instant in
        two zones as datetimes) the map is refused rather than decoded with
        an entry lost; so is a map whose keys flood one hash.
        """
        key_wt = self._type_registry.get(key_type_id)
        if key_wt is not None and (key_wt.slice_t is not None or key_wt.map_t is not None):
            raise GobDecodeError(
                f"map key type is a {'slice' if key_wt.slice_t is not None else 'map'} "
                f"(type_id {key_type_id}), which Go does not allow; a key struct "
                "holds one only through a pointer field"
            )
        count = cur.read_uint()
        result: dict[Any, Any] = {}
        # Keys per hash value, counted once a map is big enough to flood.
        hashes: dict[int, int] | None = {} if count > _FLOOD_LIMIT else None
        modulus = _HASH_MODULUS
        for i in range(count):
            if not cur.remaining():
                raise GobDecodeError(
                    f"unexpected end of message: {count} map entries announced, {i} present"
                )
            self._in_key += 1
            try:
                key = self._decode_typed(key_type_id, cur)
            finally:
                self._in_key -= 1
            value = self._decode_typed(elem_type_id, cur)
            # Python randomizes str and bytes hashes per process, and an int
            # below the hash modulus (every int64 but a few at the edges)
            # hashes to itself: a stream cannot aim those, so they are not
            # counted.
            t = type(key)
            counted = hashes is not None and not (
                t is str or t is bytes or (t is int and -modulus < key < modulus)
            )
            size = len(result) if counted else 0
            try:
                result[key] = value
            except TypeError:
                raise GobDecodeError(
                    f"map key of type {type(key).__name__} is not hashable in Python"
                ) from None
            except Exception as exc:  # a codec's value, hashing as it pleases
                raise GobDecodeError(
                    f"map key of type {type(key).__name__} failed to hash: {exc}"
                ) from exc
            if not counted or len(result) == size:
                continue
            assert hashes is not None
            h = hash(key)
            seen = hashes.get(h, 0) + 1
            if seen > _FLOOD_LIMIT:
                raise GobDecodeError(
                    f"hash flooding: more than {_FLOOD_LIMIT} of the map's keys share "
                    f"one Python hash ({h}), which would make building the dict "
                    "quadratic; no Go program's data needs that, so the stream "
                    "is refused"
                )
            hashes[h] = seen
        if len(result) < count:
            lost = count - len(result)
            raise GobDecodeError(
                f"map of {count} entries decodes to {len(result)}: {lost} of its keys "
                "are distinct in Go but equal to another here, so entries would be "
                "lost; decode with wrap_interfaces=True to keep interface keys "
                "apart (Go's int(1), int64(1), true and 1.0 are all 1 in Python), "
                "without codecs to keep time keys apart (a datetime compares "
                "instants, to the microsecond), or with string_errors='strict' "
                "or 'surrogateescape' rather than 'replace'"
            )
        return result

    def _struct_template(
        self, type_id: int, struct_t: StructWireType
    ) -> tuple[dict[str, Any], list[tuple[str, type]]]:
        """Return the zero values of struct *type_id*'s fields, caching them.

        The zeros a value can share (numbers, strings, ``None``) are in the
        dict; a slice or map field needs a fresh ``[]`` or ``{}`` per value,
        so those are listed with the factory to call.  A template is
        cached only if every field's type is defined, since a type the stream
        defines later could change a zero from ``None`` to ``[]``.
        """
        zeros: dict[str, Any] = {}
        mutable: list[tuple[str, type]] = []
        known = True
        for f in struct_t.fields:
            zero = self._zero_value_for(f.id)
            if isinstance(zero, (list, dict)):
                mutable.append((f.name, type(zero)))
                zero = None  # replaced in every copy
            zeros[f.name] = zero
            known = known and f.id in self._type_registry
        template = (zeros, mutable)
        if known:
            self._templates[type_id] = template
        return template

    def _zero_value_for(self, type_id: int) -> Any:
        """Return the Python zero value of a field of type *type_id* that was not sent.

        A slice is ``[]`` and a map ``{}``, as Go's nil slice and nil map
        decode.  A struct or an array is ``None``: Go sends every struct and
        array field, zero or not, unless it is a nil pointer (``*Point``,
        ``*[3]int``), so only a nil pointer leaves one out, and ``None``
        re-encodes as one.

        Args:
            type_id: A gob type ID (bootstrap or user-defined).

        Returns:
            The appropriate Python zero value for the type.
        """
        if type_id == BOOL:
            return False
        if type_id in (INT, UINT):
            return 0
        if type_id == FLOAT:
            return 0.0
        if type_id == STRING:
            return ""
        if type_id == BYTES:
            return b""
        if type_id == COMPLEX:
            return 0 + 0j
        wt = self._type_registry.get(type_id)
        if wt is not None:
            if wt.slice_t is not None:
                return []
            if wt.map_t is not None:
                return {}
        # A struct, an array, a marshaler or an interface: None.
        return None

    # -----------------------------------------------------------------------
    # Schemas
    # -----------------------------------------------------------------------

    def _struct_schema(self, type_id: int, struct_t: StructWireType) -> Schema:
        """Return the Schema for struct type *type_id*, building it on first use."""
        schema = self._descriptors.get(type_id)
        if schema is None:
            schema = self._describe(type_id)
        return cast(Schema, schema)

    def _describe(self, type_id: int) -> FieldType:
        """Return the field type descriptor of *type_id*, building it on first use.

        A predefined type is its own ID (``GOB_INT`` and the rest, and
        ``GOB_INTERFACE``); a struct is a ``Schema``, a marshaler a
        ``Marshaler``, and a slice, array or map a ``SliceOf``, ``ArrayOf`` or
        ``MapOf``.  So a decoded value's schema describes every field fully,
        and re-encodes in any stream.

        Each descriptor is built once and cached, and goes into the cache
        before the types inside it are described.  So a type that contains
        itself, through a struct (``type Node struct { Next *Node }``) or not
        (``type S []S``), gets a descriptor that refers to itself, as one built
        by hand with ``SliceOf(lambda: S)`` does.

        Raises:
            GobDecodeError: if the type, or a type inside it, is not one the
                stream has defined.  Nothing is cached then.
        """
        desc = self._descriptors.get(type_id)
        if desc is not None:
            return desc
        if BOOL <= type_id <= INTERFACE:
            return type_id
        if self._building is not None:
            return self._build_descriptor(type_id)
        self._building = []
        try:
            return self._build_descriptor(type_id)
        except BaseException:
            for built in self._building:
                del self._descriptors[built]
            raise
        finally:
            self._building = None

    def _build_descriptor(self, type_id: int) -> FieldType:
        """Build, cache and return the descriptor of user type *type_id* (see :meth:`_describe`)."""
        wt = self._type_registry.get(type_id)
        if wt is None:
            raise GobDecodeError(
                f"type id {type_id} cannot be described: "
                + ("it is one of gob's own types" if type_id in self._type_registry
                   else "the stream has not defined it")
            )
        if wt.struct_t is not None:
            schema = Schema(wt.struct_t.common.name)
            self._cache(type_id, schema)
            for f in wt.struct_t.fields:
                schema.fields[f.name] = self._describe(f.id)
            return schema
        kind = _marshaler_kind(wt)
        if kind:
            marshaler = Marshaler(wt.common.name, kind)
            self._cache(type_id, marshaler)
            return marshaler
        # A collection's element is given as a callable, and resolved once
        # the collection is cached, so an element that leads back to the
        # collection finds it there.
        if wt.slice_t is not None:
            slice_elem = wt.slice_t.elem
            slice_of = SliceOf(lambda: self._describe(slice_elem))
            self._cache(type_id, slice_of)
            slice_of.elem_type  # noqa: B018 -- resolve it now
            return slice_of
        if wt.array_t is not None:
            array_elem = wt.array_t.elem
            array_of = ArrayOf(lambda: self._describe(array_elem), wt.array_t.len)
            self._cache(type_id, array_of)
            array_of.elem_type  # noqa: B018 -- resolve it now
            return array_of
        assert wt.map_t is not None  # decode_wire_type guarantees one variant
        map_val = wt.map_t.elem
        key = self._describe(wt.map_t.key)
        # The key can lead back to this map (Go's type M map[[1]*M]int); if
        # it did, the map is described already.
        described = self._descriptors.get(type_id)
        if described is not None:
            return described
        map_of = MapOf(key, lambda: self._describe(map_val))
        self._cache(type_id, map_of)
        map_of.val_type  # noqa: B018 -- resolve it now
        return map_of

    def _cache(self, type_id: int, desc: FieldType) -> None:
        """Cache *desc* as the descriptor of *type_id*, during a build."""
        assert self._building is not None
        self._descriptors[type_id] = desc
        self._building.append(type_id)


class _CodecFailure(GobDecodeError):
    """A codec's exception, on its way to the struct field it was decoding.

    The nearest struct names the field and raises a plain ``GobDecodeError``
    in its place, with the codec's exception as the cause.
    """


def _marshaler_kind(wt: WireType) -> str:
    """Return ``"gob"``, ``"binary"`` or ``"text"`` for a marshaler type, else ``""``."""
    if wt.gob_encoder_t is not None:
        return "gob"
    if wt.binary_marshaler_t is not None:
        return "binary"
    if wt.text_marshaler_t is not None:
        return "text"
    return ""
