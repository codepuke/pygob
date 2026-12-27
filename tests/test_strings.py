"""Strings that are not valid UTF-8.

A Go ``string`` may hold any bytes.  pygob decodes strictly by default and
says how to accept such a string; ``string_errors="surrogateescape"`` keeps
every byte, and the encoder writes surrogate escapes back as the bytes they
stand for, so the string round-trips; ``"replace"`` loses them.

``tests/testdata/map_invalid_utf8_keys.gob`` is Go's
``map[string]int{"\\xff": 1, "\\xfe": 2}``; its sidecar quotes the keys with
``%q``, as the ``map_string_int_quoted`` case of ``tests/go_verify`` does.
"""

from __future__ import annotations

import io

import pytest

import pygob
from pygob import GOB_STRING, Decoder, GobDecodeError, GobEncodeError, GobStruct, Schema
from tests.conftest import load_testdata

DATA, SPEC = load_testdata("map_invalid_utf8_keys")


def test_strict_by_default():
    """The error names the option that accepts the string."""
    with pytest.raises(GobDecodeError, match="string_errors='surrogateescape'") as excinfo:
        pygob.decode(DATA)
    assert "not valid UTF-8" in str(excinfo.value)
    with pytest.raises(GobDecodeError, match="string_errors"):
        Decoder(io.BytesIO(DATA), string_errors="strict").decode()


def test_surrogateescape_keeps_the_bytes():
    value = pygob.decode(DATA, string_errors="surrogateescape")
    assert value == {chr(0xDCFF): 1, chr(0xDCFE): 2}
    assert [k.encode("utf-8", "surrogateescape") for k in value] == [b"\xfe", b"\xff"]
    assert Decoder(io.BytesIO(DATA), string_errors="surrogateescape").decode() == value


def test_surrogateescape_round_trips(go_verify):
    """Re-encoded, the escaped strings are the original bytes again, and Go
    reads back the two keys it wrote."""
    value = pygob.decode(DATA, string_errors="surrogateescape")
    data = pygob.encode(value)
    assert pygob.decode(data, string_errors="surrogateescape") == value

    result = go_verify("map_string_int_quoted", data)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == SPEC["value"]


def test_replace_cannot_collapse_distinct_keys():
    """Both keys become U+FFFD, which would lose an entry, so the map is
    refused, and the error names the remedy."""
    with pytest.raises(GobDecodeError, match="1 of its keys are distinct in Go but equal.*string_errors"):
        pygob.decode(DATA, string_errors="replace")
    assert pygob.decode(pygob.encode({"\ufffd": 1}), string_errors="replace") == {"\ufffd": 1}


def test_option_applies_to_every_string():
    """Struct fields, slices and top-level strings decode the same way."""
    schema = Schema("Named", Name=GOB_STRING, Tags=pygob.SliceOf(GOB_STRING))
    value = GobStruct("Named", schema, Name="a\udcffb", Tags=["\udc80", "ok"])
    data = pygob.encode(value)
    assert pygob.decode(data, string_errors="surrogateescape") == value
    assert pygob.decode(data, string_errors="replace") == {"Name": "a\ufffdb", "Tags": ["\ufffd", "ok"]}
    with pytest.raises(GobDecodeError, match="string_errors"):
        pygob.decode(data)
    assert pygob.decode(pygob.encode("\udcc3\udca9"), string_errors="strict") == "\u00e9"


def test_unknown_option():
    with pytest.raises(ValueError, match="string_errors"):
        Decoder(io.BytesIO(DATA), string_errors="ignore")


def test_unencodable_string():
    """A lone surrogate that no byte escapes to cannot be encoded."""
    with pytest.raises(GobEncodeError, match="cannot be encoded as UTF-8"):
        pygob.encode("\ud800")
