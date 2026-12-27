"""A user program written from the README and docs, checked with mypy --strict."""
from __future__ import annotations

import io
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pygob
from pygob import (
    DEFAULT_CODECS,
    GOB_BOOL,
    GOB_DURATION,
    GOB_FLOAT,
    GOB_INT,
    GOB_INTERFACE,
    GOB_STRING,
    ArrayOf,
    Codec,
    Decoder,
    Encoder,
    EndOfStreamError,
    FieldType,
    FrozenGobStruct,
    GobDecodeError,
    GobEncoded,
    GobInterface,
    GobStruct,
    MapOf,
    Marshaler,
    Schema,
    SemanticType,
    SliceOf,
    UInt,
    Unrepresentable,
    gobstruct,
    register_semantic_type,
)
from pygob.codecs import (
    TimeCodec,
    UUIDCodec,
    duration_to_timedelta,
    timedelta_to_duration,
)


@gobstruct("Point")
@dataclass
class Point:
    X: int
    Y: int


PointSchema = Schema("Point", X=GOB_INT, Y=GOB_INT)
S: SliceOf = SliceOf(lambda: S)
M: MapOf = MapOf(GOB_STRING, lambda: M)
A: ArrayOf = ArrayOf(lambda: SliceOf(A), 2)
fields: dict[str, FieldType] = {"S": S, "M": M, "A": A, "P": PointSchema, "D": GOB_DURATION}
Cycles = Schema("Cycles", **fields)

data: bytes = pygob.encode({"X": 1, "Y": 2}, schema=PointSchema)
data2: bytes = pygob.encode(Point(X=1, Y=2))
data3: bytes = pygob.encode([1, 2], elem_type=GOB_INT, array_length=2)
v = pygob.decode(data, codecs=DEFAULT_CODECS, string_errors="replace", max_depth=10,
                 zero_value_budget=math.inf, wrap_interfaces=True)
if isinstance(v, GobStruct):
    print(v.gob_type, v.gob_schema, v.go_name, v["X"], v.X, dict(v), len(v), list(v.keys()))
    v["X"] = 5
    v.go_name = "main.Point"

buf = io.BytesIO()
enc = Encoder(buf, codecs=DEFAULT_CODECS)
enc.register("main.Point", PointSchema)
enc.register("main.Point", Point.__gob_schema__)  # type: ignore[attr-defined]
enc.register_codec("UUID", UUIDCodec.encode, marshaler_type="binary")
enc.register_codec("Time", TimeCodec.encode)
enc.encode(UInt(3))
enc.encode(GobInterface("int", GOB_INT, 3))
enc.encode({FrozenGobStruct("Point", PointSchema, X=1, Y=2): "here"})
enc.encode_gob_encoded(datetime.now(timezone.utc), "Time")
enc.encode(GobEncoded("Thing", b"\x01", "binary"))
buf.seek(0)
dec = Decoder(buf, codecs={"Time": DEFAULT_CODECS["Time"]})
dec.register_codec("UUID", UUIDCodec.decode, marshaler_type="binary")
try:
    while True:
        print(dec.decode())
except EndOfStreamError:
    pass
except GobDecodeError as e:
    print(e)


def my_decode(b: bytes) -> str:
    if not b:
        raise Unrepresentable("empty")
    return b.decode()


custom = Codec(decode=my_decode, encode=lambda s: s.encode(), marshaler_type="text")
mar = Marshaler("Name", "text")
GOB_STATUS = SemanticType(wire_type=GOB_STRING, encode=str, decode=str, zero="", python_type=str)
register_semantic_type(str, GOB_STATUS)
td: timedelta = duration_to_timedelta(5)
ns: int = timedelta_to_duration(td)
u: uuid.UUID = UUIDCodec.decode(b"\x00" * 16)
t: datetime = TimeCodec.decode(b"\x01" + b"\x00" * 14)
fs: FieldType = GOB_BOOL
gi = GobInterface("[]float64", SliceOf(GOB_FLOAT), [1.0])
print(gi.go_name, gi.wire_type, gi.value, custom, mar)
ifs = Schema("Box", V=GOB_INTERFACE)
