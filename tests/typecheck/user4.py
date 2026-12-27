"""decode() takes any bytes-like buffer."""

import pygob

buf = bytearray(pygob.encode(1))
print(pygob.decode(buf))
print(pygob.decode(memoryview(buf)))
