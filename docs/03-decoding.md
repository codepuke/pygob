---
title: Decoding Values
---

# Decoding Values

## What comes back

Decoding produces plain Python types wherever it can, and needs no schema: a gob
stream carries its own type definitions inline, so it is fully
self-describing.

```python
import pygob

with open("my_file.gob", "rb") as f:
    value = pygob.decode(f.read())
```

Scalars decode to `int`, `float`, `bool`, `str`, `bytes`, and `complex`; slices
and arrays to `list`; maps to `dict`; structs to `GobStruct`; and a value of a
Go marshaler type, such as `time.Time`, to a `GobEncoded`, unless a codec turns
it into a Python value (see [Custom & Named Types](07-custom-types.md)). A map
key is decoded hashable, so a struct key is a `FrozenGobStruct` and an array key
a `tuple` (see [Collections](04-collections.md#struct-array-and-marshaler-keys)).
An interface value decodes to the value it holds, or, with
`wrap_interfaces=True` on `Decoder` or `decode()`, to a `GobInterface` that
keeps its Go type's name (see
[Interface Values](06-interfaces.md#keeping-every-go-name-wrap_interfaces)).

## `GobStruct`

A decoded struct is a `GobStruct`: a dict-like object that supports both item and
attribute access, and additionally knows its Go type name.

:::examples decode-struct

`GobStruct` supports the dict protocol: `len()`, `in`, iteration, `.keys()`,
`.values()`, `.items()`, `.get()`, `dict(...)` conversion, and `==` against
either another `GobStruct` or a plain dict. It also carries `.gob_schema`, the
full field schema, which is what allows a decoded value to be re-encoded without
any additional configuration, and, for a struct that came out of an interface,
`.go_name`, the name its type was registered under in Go (see
[Interface Values](06-interfaces.md)).

## Signedness

Go `int` and Go `uint` both decode to a plain Python `int`. The distinction is
tracked in the type registry during decoding, not carried on the value: Python
has one integer type, and inventing a second one for decoded values would make
every downstream comparison and arithmetic operation surprising. When
re-encoding, use `UInt` to restore the unsigned encoding.

## Strings that are not UTF-8

A Go `string` may hold any bytes, not only valid UTF-8. By default the decoder
is strict: such a string raises `GobDecodeError`, and the message names the
option that accepts it. `string_errors`, on `Decoder` or `decode()`, chooses
what to do instead:

```python
import pygob

data = pygob.encode({"\udcff": 1})   # Go: map[string]int{"\xff": 1}

pygob.decode(data, string_errors="surrogateescape")   # {'\udcff': 1}
pygob.decode(data, string_errors="replace")           # {'\ufffd': 1}
```

`"surrogateescape"` keeps every byte, as Python's `os.fsdecode` does: each
byte that is not part of valid UTF-8 becomes a lone surrogate, and the encoder
always writes those back as the bytes they stand for, so the string round-trips
exactly. `"replace"` puts U+FFFD in place of each invalid sequence, which reads
better but loses the bytes; a map whose keys it would make equal is refused
(see [Type Mapping & Limitations](08-type-mapping.md#limitations)).

## Errors

`decode()` raises `GobDecodeError` for a truncated stream, an unknown type id,
or malformed data, and its subclass `EndOfStreamError` when the stream has
ended cleanly. A framing error, a corrupt message length or a stream cut inside
a message, is fatal: every later `decode()` on that `Decoder` raises
`GobDecodeError` too (see [Streams](05-streams.md#decoding-until-the-stream-is-exhausted)).

```python
import pygob
from pygob import GobDecodeError

bad_bytes = b"\x03\x04\x00"   # a message cut short
try:
    pygob.decode(bad_bytes)
except GobDecodeError as e:
    print("decode failed:", e)
```

End-of-stream raising rather than returning a sentinel is what makes the
[read-until-exhausted loop](05-streams.md#decoding-until-the-stream-is-exhausted) work.

## Untrusted input

Every count and length in a gob stream comes from the stream, so the decoder
treats none of them as a promise. A slice that claims a billion elements in a
ten-byte message fails when the bytes run out, without allocating anything for
the elements that are not there; a message is read in bounded chunks, so a
forged length costs only what actually arrives. Type ids outside Go's `int32`
range, a type defined twice, and struct field numbers past the last field are
all rejected rather than wrapped or skipped. Every limit raises
`GobDecodeError`.

### Limits

| Limit | pygob | Option |
|---|---|---|
| Message size | A body of 1 GiB or more is refused. Go's own cap is 8 GiB on 64-bit platforms (1 GiB on 32-bit). | none |
| Nesting depth | 10,000 levels, and Python's recursion limit, which usually binds first; the encoder enforces the same limit, counted the same way | `max_depth` |
| Zero-value budget | 1 Mi (1,048,576) struct field slots, plus 64 per byte of message body | `zero_value_budget` |
| Interface type name | 1,024 bytes of UTF-8, as in Go; the encoder refuses to write a longer one | none |
| Type IDs | Go's `int32` range; a stream defines its own types from 64 up, as Go does | none |
| Counts and lengths | Checked against the bytes present, never allocated ahead | none |
| Map keys sharing one hash | 64 distinct keys of one map with one Python hash (see below) | none |
| Strings | Valid UTF-8 | `string_errors` (see above) |

`Decoder` takes every option, and so does `decode()`.

### Nesting depth

A self-referential type such as `type S []S` lets a stream nest one level per
byte, so `Decoder` stops at `max_depth` levels (structs, slices, arrays, maps
and interfaces each count one):

```python
import io
import pygob
from pygob import Decoder

f = io.BytesIO(pygob.encode([1, 2, 3]))
dec = Decoder(f, max_depth=100)   # the default is 10,000
```

`max_depth` must be an `int` of 1 or more: any other type, a `bool` included,
raises `TypeError`, and 0 or less `ValueError`, on `Decoder`, `decode()`,
`Encoder` and `encode()` alike.

Python's own recursion limit (`sys.getrecursionlimit()`, 1,000 frames by
default) usually binds first: each level costs two or three frames, so at the
default limit decoding stops roughly 400 to 500 levels down. That too surfaces
as `GobDecodeError`, never as `RecursionError`. To decode legitimately deeper
data, raise both limits.

`Encoder` and `encode()` take `max_depth` too, with the same default, and
count the same way, so a value that encodes at a given depth decodes with the
same `max_depth`, and one too deep to decode is refused before it is written
(see [Nesting depth](02-encoding.md#nesting-depth)).

### The zero-value budget

A struct value holds a zero for every field its type declares, sent or not, as
in Go, and those zeros cost work and memory that the stream does not pay for in
bytes. A stream could define a struct of 50,000 fields once and then send
thousands of three-byte values that set none of them. So each `Decoder` keeps a
zero-value budget of struct field slots. It starts at 1 Mi (1,048,576), every
message read adds 64 slots per byte of its body (the length prefix does not
count), and every struct value decoded spends its declared field count. A
stream that overdraws it raises `GobDecodeError`, whose message names the
option.

The rule, then: the struct values in a stream may declare, between them,
1 Mi fields plus 64 for every byte of the stream. A struct value that takes
at least one byte per 64 declared fields pays for itself; only values that are
almost entirely zero draw on the 1 Mi. For example, Go's
`make([]Wide300, n)`, a slice of all-zero values of a 300-field struct, costs
one byte per element: with `n` = 5,156 (a 7.6 KB stream) it decodes, and with
5,157 it is refused. gobts and gobdotnet draw the line at the same element. A
`Wide300` with two small fields set takes at least five bytes, which earn 320
slots, so a slice of those decodes at any length.

`zero_value_budget` sets the slots earned per byte. Raise it for data you
trust to be sparse, set it to `0` to allow only the 1 Mi, or pass `math.inf`
to turn the check off:

```python
import math
import pygob

data = pygob.encode([1, 2, 3])
pygob.decode(data, zero_value_budget=1024)
pygob.decode(data, zero_value_budget=math.inf)
```

A negative value or NaN raises `ValueError`. Each slot costs Python some tens
of bytes of memory, so at the default rate a stream can make the decoder hold
a few kilobytes for each byte it sends: linear in the input, but large.

### Hash flooding

A map decodes to a `dict`, and Python does not randomize the hashes of ints,
floats, complex numbers, tuples of them or `uuid.UUID` (the hash of its 128-bit
int). So a stream could send a `map[complex128]T`, a `map[[2]int64]T`, or with
`DEFAULT_CODECS` a `map[uuid.UUID]T`, whose keys all share one hash: valid gob,
which Go decodes in milliseconds, but each insertion would compare against
every earlier key, and 40,000 such keys took ten seconds. So the decoder counts
a big map's distinct keys per hash value, and a map in which more than 64 share
one raises `GobDecodeError` naming hash flooding. Legitimate data has no
plausible route to 65 equal full hashes: Python's int and float hashes collide
only for values that differ by multiples of 2**61 - 1. Keys whose hashes the
stream cannot choose are not counted: strings and bytes, which Python hashes
with a per-process key, and ints below 2**61 - 1, which hash to themselves.
There is no option. Counting costs about a tenth more time decoding maps of
over 64 entries, and nothing for smaller ones.
