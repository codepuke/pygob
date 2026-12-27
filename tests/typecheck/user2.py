"""docs/06-interfaces.md's @gobstruct example, imports sorted: schema_of is typed."""
import io
from dataclasses import dataclass

from pygob import (
    GOB_INTERFACE,
    GOB_STRING,
    Decoder,
    Encoder,
    Schema,
    gobstruct,
    schema_of,
)


@gobstruct("Point")
@dataclass
class Point:
    X: int
    Y: int

ContainerSchema = Schema("Container", Name=GOB_STRING, Value=GOB_INTERFACE)

buf = io.BytesIO()
enc = Encoder(buf)
enc.register("main.Point", schema_of(Point))   # Go: gob.Register(Point{})
enc.encode({"Name": "box", "Value": Point(X=10, Y=20)}, schema=ContainerSchema)

buf.seek(0)
print(Decoder(buf).decode().Value.go_name)   # main.Point
