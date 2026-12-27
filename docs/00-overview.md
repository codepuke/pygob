---
title: Overview
---

# pygob

A pure-Python encoder and decoder for Go's [`encoding/gob`](https://pkg.go.dev/encoding/gob)
binary serialization format. No dependencies beyond the standard library.

pygob is a port of `encoding/gob` that interoperates with Go both ways: a
stream Go's encoder writes decodes in Python, and a stream pygob writes decodes
in Go, within the limits stated in [Decoding Values](03-decoding.md#limits)
and [Type Mapping & Limitations](08-type-mapping.md#limitations). Its tests
check both directions against Go itself.

## Design in one paragraph

Decoded values are plain Python types wherever possible: scalars come back as
`int`, `float`, `bool`, `str`, `bytes` and `complex`, never wrapper classes,
and slices and maps as `list` and `dict`. A struct decodes to a `GobStruct`, a
dict-like object that also carries its Go type name and schema, so a decoded
struct re-encodes as it came. The few other types each say something a plain
Python value cannot: `UInt` marks an unsigned integer, `GobEncoded` holds the
bytes of a Go marshaler type such as `time.Time`, `GobInterface` names the Go
type of a value in an interface, and `FrozenGobStruct` and `FrozenMap` are a
struct and a map that can be in a map key.

## Round-trip

:::examples round-trip

## Inspecting streams without types

pygob needs no schema to decode a stream, but to look inside one without
writing any Python, use [gobspect](https://github.com/codepuke/gobspect),
a Go library that decodes gob streams without their original types, and its
command-line tool [gq](https://github.com/codepuke/gobspect/blob/main/cmd/gq/docs/00-overview.md),
which prints a stream's schema and queries its values. gobspect's
[wire-format reference](https://github.com/codepuke/gobspect/blob/main/docs/03-wire-format.md)
describes the format pygob reads and writes.

## Sister ports

The same design, and the same limits, in two other languages:

- [gobts](https://github.com/codepuke/gobts) for TypeScript and JavaScript.
- [gobdotnet](https://github.com/codepuke/gobdotnet) for C# and .NET.

## Where to go next

- [Installation](01-installation.md): `pip` or `uv`.
- [Encoding Values](02-encoding.md): the three ways to describe a struct.
- [Decoding Values](03-decoding.md): what comes back, how to work with it, and the limits on untrusted input.
- [Collections](04-collections.md): slices, maps, arrays, and nesting.
- [Streams](05-streams.md): encoding and decoding many values over one stream.
- [Interface Values](06-interfaces.md): `interface{}` fields in both directions.
- [Custom & Named Types](07-custom-types.md): `GobEncoder` types, `time.Time`, `time.Duration`.
- [Type Mapping & Limitations](08-type-mapping.md): the full table, and what pygob does not do.
