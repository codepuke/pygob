"""Exceptions for the pygob library."""


class GobError(Exception):
    """Base class for all pygob errors."""


class GobDecodeError(GobError):
    """Raised when decoding fails."""


class EndOfStreamError(GobDecodeError):
    """Raised by :meth:`Decoder.decode` when the stream ends cleanly.

    A clean end means the stream ran out exactly where a new value would have
    begun.  A stream cut anywhere else, including between a value's type
    definitions and the value itself, raises a plain :class:`GobDecodeError`.

    It subclasses :class:`GobDecodeError`, so code that treats any decode
    error as the end of the stream keeps working; catch this class instead to
    tell a finished stream from a truncated one.
    """


class GobEncodeError(GobError):
    """Raised when encoding fails."""
