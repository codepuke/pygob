"""Wire type definitions, bootstrap type IDs, and wireType struct decoding."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Union

from pygob.exceptions import GobDecodeError

if TYPE_CHECKING:
    from pygob.codec import BufferReader, CodecReader

    Reader = Union[BufferReader, CodecReader]

# ---------------------------------------------------------------------------
# Bootstrap type IDs — predefined by the gob protocol
# ---------------------------------------------------------------------------

BOOL = 1
INT = 2
UINT = 3
FLOAT = 4
BYTES = 5
STRING = 6
COMPLEX = 7
INTERFACE = 8

WIRE_TYPE = 16
ARRAY_TYPE = 17
COMMON_TYPE = 18
SLICE_TYPE = 19
STRUCT_TYPE = 20
FIELD_TYPE = 21
FIELD_TYPE_SLICE = 22
MAP_TYPE = 23

# The encoder's first user type ID. Go's own firstUserId is 64, and a Go
# process gives its first type ID 64; any ID from 64 up is valid on the wire.
FIRST_USER_ID = 65

# ---------------------------------------------------------------------------
# Wire type dataclasses — represent decoded type definitions from the stream
# ---------------------------------------------------------------------------


@dataclass
class CommonType:
    """Embedded in every wire type; carries the Go type name and assigned ID."""

    name: str = ""
    id: int = 0


@dataclass
class FieldWireType:
    """One field in a StructWireType."""

    name: str = ""
    id: int = 0  # type ID of this field's type


@dataclass
class ArrayWireType:
    """Wire representation of a Go array type."""

    common: CommonType = field(default_factory=CommonType)
    elem: int = 0  # element type ID
    len: int = 0   # fixed length


@dataclass
class SliceWireType:
    """Wire representation of a Go slice type."""

    common: CommonType = field(default_factory=CommonType)
    elem: int = 0  # element type ID


@dataclass
class StructWireType:
    """Wire representation of a Go struct type."""

    common: CommonType = field(default_factory=CommonType)
    fields: list[FieldWireType] = field(default_factory=list)


@dataclass
class MapWireType:
    """Wire representation of a Go map type."""

    common: CommonType = field(default_factory=CommonType)
    key: int = 0   # key type ID
    elem: int = 0  # element type ID


@dataclass
class GobEncoderWireType:
    """Wire representation for types implementing GobEncoder, BinaryMarshaler, or TextMarshaler."""

    common: CommonType = field(default_factory=CommonType)


@dataclass
class WireType:
    """Union container for all wire type variants (mirrors Go's wireType struct).

    Exactly one of the variant fields should be set (non-None) for a valid
    type definition.  Field positions correspond to gob struct field numbers:
      0 = array, 1 = slice, 2 = struct, 3 = map,
      4 = gob_encoder, 5 = binary_marshaler, 6 = text_marshaler
    """

    array_t: ArrayWireType | None = None
    slice_t: SliceWireType | None = None
    struct_t: StructWireType | None = None
    map_t: MapWireType | None = None
    gob_encoder_t: GobEncoderWireType | None = None
    binary_marshaler_t: GobEncoderWireType | None = None
    text_marshaler_t: GobEncoderWireType | None = None

    @property
    def common(self) -> CommonType:
        """Return the CommonType of whichever variant is set."""
        for v in (
            self.array_t,
            self.slice_t,
            self.struct_t,
            self.map_t,
            self.gob_encoder_t,
            self.binary_marshaler_t,
            self.text_marshaler_t,
        ):
            if v is not None:
                return v.common
        raise ValueError("WireType has no variant set")


# ---------------------------------------------------------------------------
# Wire type decoding — reads a wireType struct from a CodecReader stream
# ---------------------------------------------------------------------------

# Gob type IDs are int32 on the wire side of encoding/gob.
MAX_TYPE_ID = (1 << 31) - 1


def _read_fields(reader: "Reader", what: str, n_fields: int, read_field: Callable[[int], None]) -> None:
    """Walk the delta-encoded fields of one wire struct, calling *read_field* for each.

    A field number past the struct's last field means the bytes are corrupt:
    decoding on would read them as the wrong things.
    """
    field_num = -1
    while True:
        delta = reader.read_uint()
        if delta == 0:
            return
        field_num += delta
        if field_num >= n_fields:
            raise GobDecodeError(
                f"{what}: field index {field_num} out of range ({n_fields} fields)"
            )
        read_field(field_num)


def _read_type_ref(reader: "Reader", what: str) -> int:
    """Read a type ID that names another type; it must be a positive int32."""
    type_id = reader.read_int()
    if not 0 < type_id <= MAX_TYPE_ID:
        raise GobDecodeError(f"{what}: type id {type_id} out of range")
    return type_id


def _decode_common_type(reader: "Reader") -> CommonType:
    """Decode a CommonType struct (Name string, Id typeId) from the stream."""
    ct = CommonType()

    def read_field(n: int) -> None:
        if n == 0:
            ct.name = reader.read_string()
        else:
            ct.id = reader.read_int()
            if not 0 <= ct.id <= MAX_TYPE_ID:
                raise GobDecodeError(f"CommonType: type id {ct.id} out of range")

    _read_fields(reader, "CommonType", 2, read_field)
    return ct


def _decode_field_wire_type(reader: "Reader") -> FieldWireType:
    """Decode one FieldWireType struct (Name string, Id typeId) from the stream."""
    ft = FieldWireType()

    def read_field(n: int) -> None:
        if n == 0:
            ft.name = reader.read_string()
        else:
            ft.id = _read_type_ref(reader, "struct field")

    _read_fields(reader, "fieldType", 2, read_field)
    return ft


def _decode_array_wire_type(reader: "Reader") -> ArrayWireType:
    """Decode an ArrayWireType struct from the stream."""
    awt = ArrayWireType()

    def read_field(n: int) -> None:
        if n == 0:
            awt.common = _decode_common_type(reader)
        elif n == 1:
            awt.elem = _read_type_ref(reader, "array element")
        else:
            awt.len = reader.read_int()
            if awt.len < 0:
                raise GobDecodeError(f"arrayType: negative length {awt.len}")

    _read_fields(reader, "arrayType", 3, read_field)
    return awt


def _decode_slice_wire_type(reader: "Reader") -> SliceWireType:
    """Decode a SliceWireType struct from the stream."""
    swt = SliceWireType()

    def read_field(n: int) -> None:
        if n == 0:
            swt.common = _decode_common_type(reader)
        else:
            swt.elem = _read_type_ref(reader, "slice element")

    _read_fields(reader, "sliceType", 2, read_field)
    return swt


def _decode_struct_wire_type(reader: "Reader") -> StructWireType:
    """Decode a StructWireType struct from the stream."""
    swt = StructWireType()

    def read_field(n: int) -> None:
        if n == 0:
            swt.common = _decode_common_type(reader)
        else:
            # Grow the list one field at a time: the count comes from the
            # wire, and every field must still be read from it.
            count = reader.read_uint()
            fields = []
            for _ in range(count):
                fields.append(_decode_field_wire_type(reader))
            swt.fields = fields

    _read_fields(reader, "structType", 2, read_field)
    return swt


def _decode_map_wire_type(reader: "Reader") -> MapWireType:
    """Decode a MapWireType struct from the stream."""
    mwt = MapWireType()

    def read_field(n: int) -> None:
        if n == 0:
            mwt.common = _decode_common_type(reader)
        elif n == 1:
            mwt.key = _read_type_ref(reader, "map key")
        else:
            mwt.elem = _read_type_ref(reader, "map element")

    _read_fields(reader, "mapType", 3, read_field)
    return mwt


def _decode_gob_encoder_wire_type(reader: "Reader") -> GobEncoderWireType:
    """Decode a GobEncoderWireType struct (used for all three marshaler variants)."""
    gt = GobEncoderWireType()

    def read_field(n: int) -> None:
        gt.common = _decode_common_type(reader)

    _read_fields(reader, "gobEncoderType", 1, read_field)
    return gt


_VARIANTS = (
    ("array_t", _decode_array_wire_type),
    ("slice_t", _decode_slice_wire_type),
    ("struct_t", _decode_struct_wire_type),
    ("map_t", _decode_map_wire_type),
    ("gob_encoder_t", _decode_gob_encoder_wire_type),
    ("binary_marshaler_t", _decode_gob_encoder_wire_type),
    ("text_marshaler_t", _decode_gob_encoder_wire_type),
)


def decode_wire_type(reader: "Reader") -> WireType:
    """Decode a wireType struct value from *reader*.

    The reader must be positioned at the start of the wireType struct encoding
    (immediately after the type-ID field in a type-definition message).

    Dispatches on the delta-encoded field number to produce the appropriate
    variant (ArrayWireType, SliceWireType, StructWireType, MapWireType, or
    GobEncoderWireType).

    Raises:
        GobDecodeError: if the bytes are not a wireType, name a field or type
            ID out of range, or define no type or more than one.
    """
    wt = WireType()

    def read_field(n: int) -> None:
        attr, decode = _VARIANTS[n]
        setattr(wt, attr, decode(reader))

    _read_fields(reader, "wireType", len(_VARIANTS), read_field)
    variants = sum(getattr(wt, attr) is not None for attr, _ in _VARIANTS)
    if variants != 1:
        raise GobDecodeError(f"wireType defines {variants} types, want exactly 1")
    return wt
