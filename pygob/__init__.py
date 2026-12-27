"""pygob — pure-Python encoder and decoder for Go's gob binary serialization format."""

from __future__ import annotations

from io import BytesIO
from typing import Any

from pygob.codecs import DEFAULT_CODECS, Codec, Unrepresentable
from pygob.decoder import DEFAULT_MAX_DEPTH, DEFAULT_ZERO_VALUE_BUDGET, Decoder
from pygob.encoder import Encoder
from pygob.exceptions import EndOfStreamError, GobDecodeError, GobEncodeError, GobError
from pygob.types import (
    GOB_BOOL,
    GOB_BYTES,
    GOB_COMPLEX,
    GOB_DURATION,
    GOB_FLOAT,
    GOB_INT,
    GOB_INTERFACE,
    GOB_STRING,
    GOB_UINT,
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
    SemanticType,
    SliceOf,
    UInt,
    gobstruct,
    register_semantic_type,
    schema_of,
)

__all__ = [
    # Core classes
    "Encoder",
    "Decoder",
    "Schema",
    "GobStruct",
    "GobStructBase",
    "FrozenGobStruct",
    "FrozenMap",
    "UInt",
    "GobEncoded",
    "GobInterface",
    "gobstruct",
    "schema_of",
    # Semantic type aliases (named primitives)
    "SemanticType",
    "register_semantic_type",
    # Collection type descriptors
    "SliceOf",
    "MapOf",
    "ArrayOf",
    "Marshaler",
    "FieldType",
    # Type constants
    "GOB_BOOL",
    "GOB_BYTES",
    "GOB_COMPLEX",
    "GOB_DURATION",
    "GOB_FLOAT",
    "GOB_INT",
    "GOB_INTERFACE",
    "GOB_STRING",
    "GOB_UINT",
    # Exceptions
    "GobError",
    "GobDecodeError",
    "EndOfStreamError",
    "GobEncodeError",
    # Codecs
    "Codec",
    "DEFAULT_CODECS",
    "Unrepresentable",
    # Convenience functions
    "encode",
    "decode",
]


def encode(
    value: Any,
    *,
    schema: Schema | None = None,
    elem_type: FieldType | None = None,
    key_type: FieldType | None = None,
    array_length: int | None = None,
    codecs: dict[str, Codec] | None = None,
    max_depth: int = DEFAULT_MAX_DEPTH,
) -> bytes:
    """Encode *value* to gob bytes.

    Creates a one-shot :class:`Encoder` backed by a :class:`~io.BytesIO` buffer.

    Args:
        value: The Python value to encode.  May be a scalar, a
            ``GobStruct``, a ``@gobstruct``-decorated dataclass, a list,
            or a dict.
        schema: Optional :class:`Schema` when encoding a plain dict as a
            struct.  Required when *value* is a ``dict`` and the gob type
            cannot be inferred from the value alone.
        elem_type: Element type hint for list/dict values (e.g. ``GOB_INT``
            or a ``SliceOf``/``Schema``).  Required when encoding an empty
            list or dict.
        key_type: Key type hint for dict values.  Required when encoding an
            empty dict.
        array_length: When set, encode a list as a fixed-size gob array of
            this length rather than a slice.
        codecs: Optional ``dict[str, Codec]`` of built-in or custom codecs
            to install on the encoder (e.g. ``pygob.DEFAULT_CODECS``).
        max_depth: How deeply the value may nest (10,000 by default, the
            decoder's limit, counted as the decoder counts).  See
            :class:`Encoder`.

    Returns:
        The encoded gob bytes (including all necessary type definitions).

    Raises:
        GobEncodeError: if *value* cannot be encoded: see
            :meth:`Encoder.encode`.
    """
    buf = BytesIO()
    enc = Encoder(buf, codecs=codecs, max_depth=max_depth)
    enc.encode(value, schema=schema, elem_type=elem_type, key_type=key_type,
               array_length=array_length)
    return buf.getvalue()


def decode(
    data: bytes | bytearray | memoryview,
    *,
    codecs: dict[str, Codec] | None = None,
    string_errors: str = "strict",
    max_depth: int = DEFAULT_MAX_DEPTH,
    zero_value_budget: float = DEFAULT_ZERO_VALUE_BUDGET,
    wrap_interfaces: bool = False,
) -> Any:
    """Decode a gob value from *data*.

    Creates a one-shot :class:`Decoder` backed by a :class:`~io.BytesIO` buffer.

    Args:
        data: Raw gob bytes (as produced by :func:`encode` or Go's
            ``encoding/gob`` package): ``bytes``, a ``bytearray`` or a
            ``memoryview``.
        codecs: Optional ``dict[str, Codec]`` of built-in or custom codecs
            to install on the decoder (e.g. ``pygob.DEFAULT_CODECS``).
        string_errors: What to do with a string that is not valid UTF-8:
            ``"strict"`` (raise), ``"surrogateescape"`` (keep the bytes) or
            ``"replace"`` (U+FFFD).  See :class:`Decoder`.
        max_depth: How deeply values may nest (10,000 by default).
        zero_value_budget: The zero-value budget's rate, in struct field
            slots earned per byte read (64 by default; ``0`` keeps only the
            1 Mi floor, ``math.inf`` turns the check off).  See
            :class:`Decoder`.
        wrap_interfaces: Decode every interface value that is not nil to a
            :class:`GobInterface` holding its Go type's registered name, so
            it re-encodes into an interface as it came (``False`` by
            default).  See :class:`Decoder`.

    Returns:
        The decoded Python value.

    Raises:
        EndOfStreamError: if *data* is empty.
        GobDecodeError: if *data* is truncated or malformed, or the type is
            unknown.
        TypeError: if *max_depth* is not an int, or *zero_value_budget* not
            a number.
        ValueError: if *max_depth* is below 1, or *zero_value_budget*
            negative or NaN.
    """
    buf = BytesIO(data)
    dec = Decoder(
        buf,
        codecs=codecs,
        string_errors=string_errors,
        max_depth=max_depth,
        zero_value_budget=zero_value_budget,
        wrap_interfaces=wrap_interfaces,
    )
    return dec.decode()
