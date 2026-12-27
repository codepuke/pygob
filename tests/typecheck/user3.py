"""Streams other than BinaryIO: a gzip file, a pipe, a zip member (docs/05: any file-like object works)."""
import gzip
import subprocess
import zipfile

import pygob

with gzip.open("data.gob.gz", "rb") as f:          # a gzip-compressed stream
    print(pygob.Decoder(f).decode())

proc = subprocess.Popen(["producer"], stdout=subprocess.PIPE)
assert proc.stdout is not None
print(pygob.Decoder(proc.stdout).decode())          # a Go program's stdout

with zipfile.ZipFile("bundle.zip") as z, z.open("data.gob") as g:
    print(pygob.Decoder(g).decode())

with gzip.open("out.gob.gz", "wb") as w:
    pygob.Encoder(w).encode(1)
