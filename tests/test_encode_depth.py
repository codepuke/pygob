"""The encoder enforces the decoder's nesting limit, counted the same way.

``Encoder(max_depth=...)`` (and ``encode(max_depth=...)``) defaults to the
decoder's 10,000. Each struct, slice, array, map and interface value is a
level, as ``Decoder`` counts them, so a value the encoder accepts at depth N
decodes with ``max_depth=N``, and one it refuses would not. Python's
recursion limit binds first at the defaults; running out of stack is a
``GobEncodeError`` too, never a ``RecursionError``.
"""

from __future__ import annotations

import io

import pytest

import pygob
from pygob import (
    DEFAULT_MAX_DEPTH,
    GOB_INT,
    GOB_INTERFACE,
    GOB_STRING,
    ArrayOf,
    Decoder,
    Encoder,
    GobDecodeError,
    GobEncodeError,
    GobInterface,
    GobStruct,
    MapOf,
    Schema,
    SliceOf,
)

NODE = Schema("Node", V=GOB_INT)
NODE.fields["Next"] = NODE
S: SliceOf = SliceOf(lambda: S)
M: MapOf = MapOf(GOB_STRING, lambda: M)
BOX = Schema("Box", V=GOB_INTERFACE)
HOLDER = Schema("Holder", Items=SliceOf(ArrayOf(Schema("Cell", V=GOB_INTERFACE), 1)))


def _linked_list(n: int) -> dict:
    node = None
    for i in range(n):
        node = GobStruct("Node", NODE, V=i, Next=node)
    return {"value": node}


def _nested_slices(n: int) -> dict:
    value: list = []
    for _ in range(n - 1):
        value = [value]
    return {"value": value, "elem_type": S}


def _nested_maps(n: int) -> dict:
    value: dict = {}
    for _ in range(n - 1):
        value = {"k": value}
    return {"value": value, "key_type": GOB_STRING, "elem_type": M}


def _interface_chain(n: int) -> dict:
    """Box{V: Box{V: ...}} through interfaces, ending in a nil interface."""
    value = None
    for _ in range(n):
        value = GobInterface("main.Box", BOX, {"V": value})
    return {"value": value}


def _interface_scalar(n: int) -> dict:
    """[[...[any(int(1))]...]]: slices, then an interface holding a scalar."""
    value: object = [GobInterface("int", GOB_INT, 1)]
    for _ in range(n - 1):
        value = [value]
    inner: SliceOf = SliceOf(GOB_INTERFACE)
    for _ in range(n - 1):
        inner = SliceOf(inner)
    return {"value": value, "elem_type": inner.elem_type}


def _cells(n: int) -> dict:
    """A struct of slices of arrays of structs whose interfaces hold the same."""
    cell = None
    for _ in range(n):
        cell = GobInterface("main.Holder", HOLDER, {"Items": [[{"V": cell}]]})
    return {"value": cell}


SHAPES = [_linked_list, _nested_slices, _nested_maps, _interface_chain, _interface_scalar, _cells]


def _encode(kwargs: dict, max_depth: int) -> bytes:
    kwargs = dict(kwargs)
    value = kwargs.pop("value")
    buf = io.BytesIO()
    Encoder(buf, max_depth=max_depth).encode(value, **kwargs)
    return buf.getvalue()


def _decodes(data: bytes, max_depth: int) -> bool:
    try:
        Decoder(io.BytesIO(data), max_depth=max_depth).decode()
    except GobDecodeError as exc:
        assert "max_depth" in str(exc)
        return False
    return True


@pytest.mark.parametrize("shape", SHAPES, ids=[s.__name__.strip("_") for s in SHAPES])
@pytest.mark.parametrize("size", [3, 12])
def test_encoder_counts_as_the_decoder_does(shape, size):
    """The least max_depth the decoder needs is the least the encoder accepts."""
    kwargs = shape(size)
    data = _encode(kwargs, max_depth=1000)
    need = next(d for d in range(1, 1000) if _decodes(data, d))
    assert not _decodes(data, need - 1)
    assert _encode(kwargs, max_depth=need) == data
    with pytest.raises(GobEncodeError, match=rf"value nests deeper than max_depth \({need - 1}\)"):
        _encode(kwargs, max_depth=need - 1)


def test_limit_and_limit_plus_one():
    """50 levels encode and decode at max_depth 50; 51 do neither."""
    at, over = _nested_slices(50), _nested_slices(51)
    data = _encode(at, max_depth=50)
    assert _decodes(data, 50)
    with pytest.raises(GobEncodeError, match=r"max_depth \(50\)"):
        _encode(over, max_depth=50)
    assert not _decodes(_encode(over, max_depth=51), 50)


def test_scalars_take_no_level():
    """A struct of scalars is one level; a nil interface is one too, as for
    the decoder; a slice inside a slice is two."""
    point = Schema("Point", X=GOB_INT, Y=GOB_INT)
    assert pygob.decode(pygob.encode({"X": 1}, schema=point, max_depth=1), max_depth=1) == {"X": 1, "Y": 0}
    assert pygob.decode(pygob.encode(None, max_depth=1), max_depth=1) is None
    with pytest.raises(GobEncodeError, match=r"max_depth \(1\)"):
        pygob.encode([[1]], elem_type=SliceOf(GOB_INT), max_depth=1)


_MAKERS = [
    lambda depth: Decoder(io.BytesIO(), max_depth=depth),
    lambda depth: Encoder(io.BytesIO(), max_depth=depth),
    lambda depth: pygob.decode(pygob.encode(1), max_depth=depth),
    lambda depth: pygob.encode(1, max_depth=depth),
]
_MAKER_IDS = ["Decoder", "Encoder", "decode", "encode"]


@pytest.mark.parametrize("make", _MAKERS, ids=_MAKER_IDS)
@pytest.mark.parametrize("depth", [True, False, 1.5, "10", None, 10.0], ids=repr)
def test_max_depth_must_be_an_int(make, depth):
    with pytest.raises(TypeError, match=rf"max_depth must be an int, got {type(depth).__name__}"):
        make(depth)


@pytest.mark.parametrize("make", _MAKERS, ids=_MAKER_IDS)
@pytest.mark.parametrize("depth", [0, -1, -(2**70)])
def test_max_depth_must_be_positive(make, depth):
    with pytest.raises(ValueError, match=rf"max_depth must be 1 or more, got {depth}"):
        make(depth)


@pytest.mark.parametrize("make", _MAKERS, ids=_MAKER_IDS)
def test_max_depth_of_one_is_taken(make):
    make(1)


def test_default_is_the_decoders():
    assert Encoder(io.BytesIO())._max_depth == DEFAULT_MAX_DEPTH == 10_000


@pytest.mark.parametrize(
    "build",
    [
        lambda: _linked_list(5000),
        lambda: _nested_slices(5000),
        lambda: _interface_chain(5000),
    ],
    ids=["linked-list", "nested-slices", "interface-chain"],
)
def test_python_recursion_limit_is_an_encode_error(build):
    """At the default max_depth, Python's recursion limit binds first: a
    GobEncodeError, and the encoder is still usable."""
    kwargs = build()
    value = kwargs.pop("value")
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="recursion limit") as info:
        enc.encode(value, **kwargs)
    assert info.value.__cause__ is None and info.value.__suppress_context__
    enc.encode({"V": 1, "Next": None}, schema=NODE)
    assert pygob.decode(buf.getvalue()) == {"V": 1, "Next": None}


def test_list_that_contains_itself():
    loop: list = []
    loop.append(loop)
    with pytest.raises(GobEncodeError, match="nests deeper"):
        pygob.encode(loop, elem_type=S, max_depth=100)
    with pytest.raises(GobEncodeError, match="recursion limit"):
        pygob.encode(loop, elem_type=S)


def test_deep_type_is_an_encode_error():
    """A descriptor nested past the recursion limit fails in the type walk,
    which rolls back, as any failed walk does."""
    deep: object = GOB_INT
    for _ in range(5000):
        deep = SliceOf(deep)
    enc = Encoder(io.BytesIO())
    with pytest.raises(GobEncodeError, match="recursion limit"):
        enc.encode([], elem_type=deep)
    assert enc._collection_registry == {} and enc._next_id == pygob.wire.FIRST_USER_ID
