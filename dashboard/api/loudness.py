"""Per-second loudness envelope of an Ogg Opus chunk, via libopus (ctypes).

Scale: RMS in dBFS mapped linearly from FLOOR_DB (0.0) to CEIL_DB (1.0) and
clamped, so recorded near-silence is close to 0 and normal speech near 1.
"""
from __future__ import annotations

import array
import ctypes
import ctypes.util
import math
import struct
import threading

RATE = 8000
FLOOR_DB = -60.0
CEIL_DB = -15.0
MAX_FRAME = RATE * 120 // 1000

_lib = None
_lib_lock = threading.Lock()


class OggError(ValueError):
    pass


def _opus():
    global _lib
    with _lib_lock:
        if _lib is None:
            names = [ctypes.util.find_library("opus"), "libopus.so.0", "/opt/homebrew/lib/libopus.dylib"]
            for name in filter(None, names):
                try:
                    lib = ctypes.CDLL(name)
                    break
                except OSError:
                    continue
            else:
                raise OSError("libopus not found")
            lib.opus_decoder_create.restype = ctypes.c_void_p
            lib.opus_decoder_create.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
            lib.opus_decode_float.restype = ctypes.c_int
            lib.opus_decode_float.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32,
                                              ctypes.POINTER(ctypes.c_float), ctypes.c_int, ctypes.c_int]
            lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
            _lib = lib
        return _lib


def ogg_packets(data: bytes):
    pos, serial, partial = 0, None, b""
    while pos < len(data):
        if data[pos:pos + 4] != b"OggS":
            raise OggError(f"no page at byte {pos}")
        if pos + 27 > len(data):
            raise OggError("truncated page header")
        page_serial = struct.unpack_from("<I", data, pos + 14)[0]
        nseg = data[pos + 26]
        lacing = data[pos + 27:pos + 27 + nseg]
        body = pos + 27 + nseg
        if serial is None:
            serial = page_serial
        off = body
        for lace in lacing:
            if page_serial == serial:
                partial += data[off:off + lace]
                if lace < 255:
                    yield partial
                    partial = b""
            off += lace
        if off > len(data):
            raise OggError("truncated page body")
        pos = off


def envelope(ogg: bytes) -> list[float]:
    packets = ogg_packets(ogg)
    head = next(packets, b"")
    if not head.startswith(b"OpusHead") or len(head) < 19:
        raise OggError("not an Ogg Opus stream")
    channels, pre_skip = head[9], struct.unpack_from("<H", head, 10)[0]
    next(packets, None)  # OpusTags
    lib = _opus()
    err = ctypes.c_int()
    dec = lib.opus_decoder_create(RATE, channels, ctypes.byref(err))
    if err.value != 0 or not dec:
        raise OSError(f"opus_decoder_create failed: {err.value}")
    pcm = (ctypes.c_float * (MAX_FRAME * channels))()
    samples = array.array("f")
    skip = pre_skip * RATE // 48000
    try:
        for pkt in packets:
            got = lib.opus_decode_float(dec, pkt, len(pkt), pcm, MAX_FRAME, 0)
            if got < 0:
                raise OggError(f"opus decode error {got}")
            frame = memoryview(pcm).cast("B").cast("f")[: got * channels : channels]
            samples.extend(frame[skip:])
            skip = max(0, skip - got)
    finally:
        lib.opus_decoder_destroy(dec)
    out = []
    for start in range(0, len(samples), RATE):
        sec = samples[start:start + RATE]
        if len(sec) >= RATE // 4:
            out.append(_scale(math.sumprod(sec, sec) / len(sec)))
    return out


def _scale(mean_sq: float) -> float:
    db = 10 * math.log10(mean_sq + 1e-12)
    return round(min(1.0, max(0.0, (db - FLOOR_DB) / (CEIL_DB - FLOOR_DB))), 3)
