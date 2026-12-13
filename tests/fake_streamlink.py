#!/usr/bin/env python3
"""Sustituto de streamlink: el comportamiento depende de la URL. Anota cada arranque."""
import os
import sys
import time

url, quality = sys.argv[1], sys.argv[2]
with open(os.environ["FAKE_STREAMLINK_LOG"], "a") as f:
    f.write(f"{os.getpid()} {url} {quality}\n")

if "fail" in url:
    sys.exit("error: No playable streams found")
if "hang" in url:
    time.sleep(60)

out = sys.stdout.buffer
if "mp4" in url:
    out.write(b"\x00\x00\x00\x18ftypmp42")
    packet = b"m" * 188
else:
    packet = b"\x47" + b"t" * 187

if "flood" in url:
    while True:
        out.write(packet * 500)
while True:
    # Trozos que no coinciden con el límite de paquete
    out.write((packet * 3)[:300])
    out.write((packet * 3)[300:])
    out.flush()
    time.sleep(0.01)
