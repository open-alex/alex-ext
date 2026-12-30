"""Local wake/1 framing and the sample's prefix digest."""
import hashlib
import json
import os
import time

EMPTY = "0" * 64
SOCKET = "wake.sock"


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def frame(obj):
    return (encode(obj) + "\n").encode("utf-8")


def extend(previous, event):
    return hashlib.sha256(bytes.fromhex(previous) + frame(event)).hexdigest()


def report(kind, **params):
    print(encode(dict(type=kind, at=time.monotonic_ns(), pid=os.getpid(), **params)), flush=True)
