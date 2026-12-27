---
title: Streams
---

# Streams

Go's `encoding/gob` is designed around a stream carrying many values, not a
single self-contained blob. `Encoder` and `Decoder` model that directly; the
`pygob.encode` / `pygob.decode` convenience functions are one-shot wrappers over
a `BytesIO`.

## Encoding many values

A type definition is emitted the first time a type is used on a stream, and
reused by every later value of that type. Encoding two `Point` values over one
`Encoder` is therefore substantially smaller than encoding them separately.

:::examples stream-multiple-values

This is also why type ids are a property of the stream rather than of the value.
A standalone pygob encode always assigns the first user type id 65; a Go process
that has already registered other types will assign something else. Both are
correct, and both decode identically, which is why byte-for-byte comparison
against a Go-generated file is only meaningful for scalars.

## Decoding until the stream is exhausted

`decode()` raises `EndOfStreamError` when there is nothing left to read, so a
read-everything loop is a `try`/`except`:

:::examples end-of-stream

Only a stream that stops exactly where a new value would begin ends cleanly. One
cut anywhere else (inside a message, or between a value's type definitions and
the value itself) raises a plain `GobDecodeError`, which the loop above lets
through. `EndOfStreamError` is a subclass of `GobDecodeError`, so a loop that
catches the broader class still terminates; it just cannot tell a finished
stream from a damaged one.

Most errors spoil only the value they occur in: a value of an unknown type, a
string that is not UTF-8, a codec that rejects its bytes. The message around it
was well framed, so the next `decode()` reads on from the next message. A
framing error is different, because after one the decoder cannot tell where
the next message starts: a message length longer than 8 bytes, a length at or
over the 1 GiB limit, or a stream that ends inside a length or a message body.
Those are fatal. Every later `decode()` raises `GobDecodeError` ("gob stream
unusable after an earlier framing error: ...", with the first error as its
`__cause__`), and none raises `EndOfStreamError`, so a damaged stream is never
taken for a finished one. (Go's decoder reads on from the wrong place, decodes
garbage, and loses the values after it.)

Any file-like object works: a real file, a socket wrapped in a file object, a
`gzip` or `zipfile` member, a subprocess's stdout, or a `BytesIO`. `Decoder`
needs only a `read(n)` method that returns `bytes`, and `Encoder` only a
`write(b)` method, and the annotations say exactly that, so a type checker
accepts all of them; `pygob.decode` takes `bytes`, a `bytearray` or a
`memoryview`. `Decoder` reads only as far as each message requires, so it can be
pointed at a stream that is still being written.

One value can span several messages. When a value holds an interface whose
concrete type the stream has not defined yet, Go's encoder ends the message
after that type's definition and carries on with the value in the next one;
`decode()` follows it across, and returns once the whole value has arrived.
