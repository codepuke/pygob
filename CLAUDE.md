# pygob

A pure-Python encoder and decoder for Go's `gob` binary serialization format.

## Project philosophy

- **Decode to plain Python types wherever possible.** Scalars (int, float, bool, str, bytes, complex) decode to native Python types, never wrapper classes. Structs decode to `GobStruct`, which acts as a dict with attribute access and carries its Go type name, schema and, from an interface, `go_name`; a struct map key decodes to `FrozenGobStruct`; a marshaler value no codec claims decodes to `GobEncoded`.
- **Encode with schemas, not wrappers.** The wrappers are few and each settles something Python cannot say: `UInt` (the signed/unsigned int ambiguity), `GobInterface` (the Go name of a non-struct value in an interface), `GobEncoded` (marshaler bytes kept verbatim). Structs are encoded by pairing a plain dict with a `Schema` object, or by passing a `GobStruct` (which already carries its schema), or via a `@gobstruct` decorated dataclass.
- **Round-tripping works.** `decode → encode` preserves wire-level fidelity for structs because `GobStruct` carries its schema internally.

## Architecture

```
pygob/
├── __init__.py          # Public API re-exports
├── types.py             # GobStruct, FrozenGobStruct, UInt, Schema, @gobstruct, SemanticType, GobEncoded, GobInterface
├── codec.py             # Low-level: encode/decode unsigned ints, signed ints, floats, etc.
├── codecs.py            # Built-in codecs (time.Time, uuid.UUID), Unrepresentable
├── wire.py              # Wire type definitions, bootstrap type IDs (1-23), wireType struct decoding
├── decoder.py           # Decoder class: stream-oriented, reads type defs + values; the limits
├── encoder.py           # Encoder class: stream-oriented, emits type defs + values
├── py.typed             # PEP 561 marker: the annotations are checked by mypy --strict

tests/
├── generate_testdata.go # Go program: encodes values → .gob + .json sidecar files
├── go_verify/
│   └── main.go          # Go program: reads gob from stdin, decodes, writes JSON to stdout
├── testdata/             # Generated .gob and .json files (committed to repo)
├── conftest.py           # Fixtures: testdata loader, go_verify subprocess helper
├── test_codec.py         # Low-level encode/decode of uint/int/float/etc.
├── test_decoder.py       # Full message decoding against Go-generated .gob files
├── test_encoder.py       # Encoding + Python round-trip tests
├── test_go_verify.py     # Cross-validation: Python encodes → Go decodes and verifies
├── test_types.py         # GobStruct, Schema, @gobstruct, UInt
├── test_error_handling.py # Malformed input and the limits (depth, zero-value budget)
├── test_examples.py      # The codepuke.com snippets (never rename snippet markers or topic ids)
├── test_docs.py          # Every ```python block in README.md and docs/ runs on its own
├── test_typing.py        # mypy --strict over pygob/ (config in pyproject.toml)
└── test_*.py             # Interfaces, map keys, marshalers, strings, integration

tests/go.mod              # Go module github.com/codepuke/pygob/tests: generate_testdata.go and go_verify/
```

## Gob wire format summary

### Encoding primitives

**Unsigned int:** value < 128 → single byte. Otherwise big-endian minimal bytes preceded by one byte = negated byte count. Examples: 0→`00`, 127→`7f`, 128→`ff 80`, 256→`fe 01 00`.

**Signed int:** zigzag into unsigned. `if i < 0: u = (~i << 1) | 1` else `u = i << 1`. Then encode as unsigned.

**Bool:** unsigned int, 0=false, 1=true.

**Float:** IEEE 754 float64 bits, byte-reversed (exponent first for compression), encoded as unsigned int.

**Complex:** two floats (real, imaginary), each encoded as above.

**String / []byte:** unsigned int length prefix, then raw bytes.

### Composite types

**Slice/Array:** unsigned int count, then N elements encoded in sequence.

**Map:** unsigned int count, then N (key, value) pairs.

**Struct:** sequence of (delta-encoded field number, field value) pairs. Delta=0 terminates. Field numbers start at -1 conceptually, so first field transmits delta=1 for field 0. Zero-valued fields are omitted.

### Top-level messages

A gob stream is: `(byteCount message)*`

Each message is either:
- **Type definition:** `int(-typeId) encodingOfWireType` — defines a new type
- **Value:** `int(typeId) encodingOfValue` — sends a value of a known type

Non-struct top-level values are wrapped as a singleton struct field (delta=0, value, then struct terminator 0x00).

### Bootstrap type IDs

```
bool=1, int=2, uint=3, float=4, []byte=5, string=6, complex=7, interface=8
WireType=16, ArrayType=17, CommonType=18, SliceType=19, StructType=20, FieldType=21, fieldTypeSlice=22, MapType=23
Go's firstUserId is 64: the first user type a Go process defines gets ID 64, and Go's decoder rejects definitions below it. pygob's encoder starts at 65 (FIRST_USER_ID); any ID from 64 up is valid, so this is harmless.
```

### wireType structure (what type definitions encode)

wireType is a struct with fields at these positions:
- 0: ArrayT  → {CommonType, Elem typeId, Len int}
- 1: SliceT  → {CommonType, Elem typeId}
- 2: StructT → {CommonType, Field []fieldType}
- 3: MapT    → {CommonType, Key typeId, Elem typeId}
- 4: GobEncoderT → {CommonType}
- 5: BinaryMarshalerT → {CommonType}
- 6: TextMarshalerT → {CommonType}

CommonType is: {Name string, Id int}
fieldType is: {Name string, Id int}

## Design decisions (FINAL — do not deviate)

### Decoded types

| Gob type | Python type | Notes |
|----------|-------------|-------|
| int | `int` | Plain Python int |
| uint | `int` | Plain Python int (signedness tracked in type registry) |
| bool | `bool` | |
| float | `float` | |
| complex | `complex` | |
| string | `str` | Strict UTF-8 by default; `string_errors="surrogateescape"` keeps any bytes (the encoder always writes surrogate escapes back as bytes), `"replace"` uses U+FFFD |
| []byte | `bytes` | |
| slice | `list` | A `tuple` when it sits inside a map key |
| array | `list` | Array length not preserved on the value; a `tuple` as a map key; an absent field (only a nil `*[N]T` is omitted) is `None` |
| map | `dict` | A `FrozenMap` when it sits inside a map key |
| struct | `GobStruct` | Dict-like with `.gob_type` name and attribute access; a hashable `FrozenGobStruct` as a map key (both share the read-only base `GobStructBase`) |
| interface | decoded inner value with `.gob_type` on structs; with `wrap_interfaces=True`, `GobInterface(go_name, descriptor, value)` | |
| GobEncoder/BinaryMarshaler/TextMarshaler | `GobEncoded(type_name, data, kind)` | kind is "gob", "binary" or "text"; immutable, hashable; or a codec's value |

### Encoding types

| Python type | Gob type | Notes |
|-------------|----------|-------|
| `int` | signed int | Default; range-checked (int64, or uint64 for an unsigned slot); a `bool` is refused |
| `UInt(n)` | unsigned int | The one scalar wrapper type |
| `bool` | bool | Only a `bool`; an `int` is refused |
| `float` | float64 | |
| `complex` | complex128 | |
| `str` | string | |
| `bytes`, `bytearray`, `memoryview` | []byte | |
| `list` (or `tuple` in a slice slot) | slice | Element type inferred or from schema; an empty slice field is omitted, as Go does |
| `dict` or any mapping | map | Key/elem types inferred or from schema; an empty map field is sent, as Go does |
| `tuple` | array | Length from the tuple; what an array map key decodes to |
| `GobStruct` / `FrozenGobStruct` | struct | Schema carried internally |
| plain dict + Schema | struct | Schema provides type name and field types |
| `@gobstruct` dataclass | struct | Schema derived from type annotations |
| `GobInterface(go_name, wire_type, value)` | interface | In an interface field, element or key; a top-level interface value (type ID 8) at the top level |

### UInt

```python
class UInt(int):
    """Marker for unsigned int encoding. Subclasses int so it works everywhere."""
    pass
```

### Schema

```python
PointSchema = Schema("Point", X=GOB_INT, Y=GOB_INT)
encoder.encode({"X": 22, "Y": 33}, schema=PointSchema)
```

A collection descriptor takes its element (`MapOf`: its values) as a zero-argument callable to contain itself: `S: SliceOf = SliceOf(lambda: S)` is Go's `type S []S`. `elem_type`/`val_type` are properties that call it once. The decoder builds such descriptors for cyclic wire types (one cached descriptor per type ID); the encoder gives a collection its ID when the walk comes back to the same descriptor object while resolving its element, and identifies that descriptor by reference.

### @gobstruct decorator

```python
@gobstruct("Point")
@dataclass
class Point:
    X: int          # inferred → GOB_INT
    Y: int

@gobstruct("Person")
@dataclass
class Person:
    Name: str       # inferred → GOB_STRING
    Age: int
    Location: Point  # nested struct, schema auto-derived

encoder.encode(Point(X=22, Y=33))
encoder.encode(Person(Name="Alice", Age=30, Location=Point(X=10, Y=20)))
```

### GobStruct

```python
class GobStruct:
    """Decoded gob struct. Acts like a dict with attribute access."""
    gob_type: str               # Go type name, e.g. "Point"
    gob_schema: Schema          # Full field schema for re-encoding
    go_name: str | None         # gob.Register name, e.g. "main.Point", if it came from an interface
    # supports: result["X"], result.X, dict(result), iter, len, ==  (go_name is not compared)
```

### Interface values

Decoded as the inner concrete value. If the concrete value is a struct, it's a `GobStruct` with `.gob_type` set and `.go_name` holding the registered name the stream sent (`main.Point`, `*main.Point`). The encoder needs the concrete type's Go name; for a struct it uses the carried `go_name`, then the name `Encoder.register` gave the schema's definition (identical definitions share one type ID and one registration), then the bare schema name:

```python
encoder.register("main.Point", PointSchema)
encoder.encode({"Name": "box", "Value": point}, schema=ContainerSchema)
```

With `Decoder(..., wrap_interfaces=True)` (or `decode(..., wrap_interfaces=True)`) every non-nil interface value, at any depth and at the top level, decodes to `GobInterface(name as sent, descriptor, value)`, the descriptor being the decoder's cached one for that type ID (a struct's is its `gob_schema`). Off by default.

Any value can be wrapped in `GobInterface(go_name, wire_type, value)`, which names its Go type (`reflect.Type.String()`: `int`, `[]int`, `[]uint8`, `map[string]int`, or the `gob.Register` name). At the top level it is written as a top-level interface value (type ID 8), as Go's `Encode(&x)` with `x any` does. Go pre-registers basic types and slices of them, not maps: go_verify registers `map[string]int{}` and `[]interface{}{}`.

### GobEncoder / BinaryMarshaler / TextMarshaler

Decoded as `GobEncoded(type_name, data, kind)`: an immutable, hashable wrapper holding the type name, the opaque bytes, and which interface wrote them (`"gob"`, `"binary"`, `"text"`). The encoder writes a `GobEncoded` back verbatim with its kind, bypassing codecs. Decoded schemas describe marshaler fields as `Marshaler(type_name, kind)`. Users can register custom codecs:

```python
decoder.register_codec("Time", decode_fn=my_time_decoder)                       # kind "gob"
decoder.register_codec("UUID", UUIDCodec.decode, marshaler_type="binary")
```

A codec applies only to values of its kind (`Codec.marshaler_type`, or `register_codec`'s `marshaler_type`); a value of another kind stays a `GobEncoded`.

A codec's decode function raises `pygob.Unrepresentable` for valid bytes its Python type cannot hold; the decoder then returns the `GobEncoded`. The built-in time codec accepts exactly what Go's `time.Time.UnmarshalBinary` accepts (version 1 at 15 bytes, version 2 at 16).

## Tooling

- **uv** for project management (NO pip, NO poetry, NO setup.py)
- **pytest** for testing
- **No `src/` directory** — `pygob/` package is at root
- **Go test artifacts** live in `tests/testdata/`, generated by `tests/generate_testdata.go`
- **`tests/go.mod`** for the Go test code, module `github.com/codepuke/pygob/tests`. Not at the root, so a `v0.1.0` tag is not a Go module version

## Commands

```bash
uv run pytest                          # run all tests
uv run pytest tests/test_codec.py      # run one file
uv run pytest -x                       # stop on first failure
uv run pytest tests/test_go_verify.py  # run Go cross-validation tests (requires go on PATH)
go -C tests run generate_testdata.go   # regenerate test fixtures (deterministic)
go -C tests vet ./...                  # vet the generator and go_verify
uv run mypy                            # strict type check of pygob/ (test_typing.py runs it too)
uv run --locked pytest                 # what CI runs (.github/workflows/test.yml), after gofmt, vet and a fixture check
go -C tests run ./go_verify struct_simple < tests/testdata/struct_simple.gob  # manually test Go verifier
```

## Testing strategy

Three layers of validation, each catching different classes of bugs:

1. **Go→Python (decoder tests):** `tests/testdata/` contains `.gob` files generated by Go (`tests/generate_testdata.go`), plus `.json` sidecar files describing expected decoded values. Python tests decode the `.gob` file and assert against the `.json` sidecar.

2. **Python→Python (round-trip tests):** Encode a Python value → decode it back → verify values match. Catches asymmetric encoder/decoder bugs but NOT symmetric ones.

3. **Python→Go (cross-validation tests):** Encode a Python value → pipe bytes to `go run ./go_verify <test_name>` (run in `tests/`) → assert Go successfully decodes it and the values match. This is the authoritative proof that Python produces Go-compatible output. These tests use `pytest.skip()` when Go isn't on PATH, so they never cause CI failures in Go-free environments.

The Go verifier (`tests/go_verify/main.go`) reads gob from stdin, decodes into the correct Go type for the given test case name, and writes JSON to stdout: `{"ok": true, "value": ...}` or `{"ok": false, "error": "..."}`.

Byte-level comparison against Go `.gob` files is a secondary check used where deterministic (scalars, simple structs). It is NOT reliable for maps (Go's iteration order varies) or any type where encoder choices are valid but non-unique.

## Code style

- Type hints everywhere: `mypy --strict` passes (`[tool.mypy]` in pyproject.toml; `tests/test_typing.py` runs it). A field type descriptor is annotated `FieldType`
- Docstrings on all public classes and methods
- No dependencies beyond the standard library
- Raise specific exceptions: `GobDecodeError`, `GobEncodeError`