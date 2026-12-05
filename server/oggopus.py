"""Minimal Ogg Opus muxer and demuxer (RFC 3533 framing, RFC 7845 mapping).

The pendant sends bare Opus packets. Wrapping them in Ogg, without
re-encoding, makes each chunk a standard playable .ogg file that ffmpeg,
LocalAI and any player can read.
"""

from __future__ import annotations

import os
import struct

OGG_CRC_POLY = 0x04C11DB7
OPUS_PRE_SKIP = 312
MAX_SEGMENTS_PER_PAGE = 255
PACKETS_PER_PAGE = 50


def _crc_table() -> list[int]:
    table = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            r = ((r << 1) ^ OGG_CRC_POLY) if r & 0x80000000 else (r << 1)
        table.append(r & 0xFFFFFFFF)
    return table


_CRC_TABLE = _crc_table()


def ogg_crc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC_TABLE[((crc >> 24) & 0xFF) ^ b]
    return crc


_SILK_SIZES = (480, 960, 1920, 2880)
_HYBRID_SIZES = (480, 960)
_CELT_SIZES = (120, 240, 480, 960)


def opus_packet_samples(packet: bytes) -> int:
    """Duration of one Opus packet in 48 kHz samples, from its TOC byte."""
    if not packet:
        raise ValueError("empty opus packet")
    toc = packet[0]
    config = toc >> 3
    if config < 12:
        frame = _SILK_SIZES[config % 4]
    elif config < 16:
        frame = _HYBRID_SIZES[config % 2]
    else:
        frame = _CELT_SIZES[config % 4]
    code = toc & 0x03
    if code == 0:
        frames = 1
    elif code in (1, 2):
        frames = 2
    else:
        if len(packet) < 2:
            raise ValueError("code 3 opus packet without frame count byte")
        frames = packet[1] & 0x3F
        if frames == 0:
            raise ValueError("code 3 opus packet with zero frames")
    total = frame * frames
    if total > 5760:
        raise ValueError("opus packet longer than 120 ms")
    return total


def _lacing(length: int) -> bytes:
    return bytes([255] * (length // 255) + [length % 255])


def _page(serial: int, seq: int, granule: int, flags: int, packets: list[bytes]) -> bytes:
    segments = b"".join(_lacing(len(p)) for p in packets)
    if len(segments) > MAX_SEGMENTS_PER_PAGE:
        raise ValueError("too many segments for one ogg page")
    header = struct.pack(
        "<4sBBqIIIB", b"OggS", 0, flags, granule, serial, seq, 0, len(segments)
    )
    page = bytearray(header + segments + b"".join(packets))
    struct.pack_into("<I", page, 22, ogg_crc(bytes(page)))
    return bytes(page)


def opus_head(channels: int = 1, input_rate: int = 16000) -> bytes:
    return struct.pack("<8sBBHIhB", b"OpusHead", 1, channels, OPUS_PRE_SKIP, input_rate, 0, 0)


def opus_tags(vendor: bytes = b"omi-ingest") -> bytes:
    return b"OpusTags" + struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", 0)


def mux(packets: list[bytes], input_rate: int = 16000, serial: int | None = None) -> tuple[bytes, int]:
    """Wrap Opus packets in a single-stream Ogg file.

    Returns (file bytes, audio duration in 48 kHz samples, pre-skip excluded).
    """
    if not packets:
        raise ValueError("no opus packets")
    if serial is None:
        serial = int.from_bytes(os.urandom(4), "little")
    out = [
        _page(serial, 0, 0, 0x02, [opus_head(1, input_rate)]),
        _page(serial, 1, 0, 0x00, [opus_tags()]),
    ]
    seq = 2
    granule = OPUS_PRE_SKIP
    batch: list[bytes] = []
    batch_segments = 0
    for i, pkt in enumerate(packets):
        if len(pkt) > 255 * 254:
            raise ValueError("opus packet too large")
        segs = len(pkt) // 255 + 1
        if batch and (len(batch) >= PACKETS_PER_PAGE or batch_segments + segs > MAX_SEGMENTS_PER_PAGE):
            out.append(_page(serial, seq, granule, 0x00, batch))
            seq += 1
            batch, batch_segments = [], 0
        granule += opus_packet_samples(pkt)
        batch.append(pkt)
        batch_segments += segs
        if i == len(packets) - 1:
            out.append(_page(serial, seq, granule, 0x04, batch))
    return b"".join(out), granule - OPUS_PRE_SKIP


def demux(data: bytes) -> tuple[bytes, list[bytes]]:
    """Return (OpusHead packet, audio packets) of a single-stream Ogg Opus file.

    Verifies every page CRC. Used by tests and the canary client.
    """
    packets: list[bytes] = []
    partial = b""
    pos = 0
    while pos < len(data):
        if data[pos : pos + 4] != b"OggS":
            raise ValueError(f"bad ogg capture pattern at {pos}")
        nsegs = data[pos + 26]
        table = data[pos + 27 : pos + 27 + nsegs]
        body_start = pos + 27 + nsegs
        body_len = sum(table)
        page = bytearray(data[pos : body_start + body_len])
        want = struct.unpack_from("<I", page, 22)[0]
        struct.pack_into("<I", page, 22, 0)
        if ogg_crc(bytes(page)) != want:
            raise ValueError(f"bad ogg crc at {pos}")
        off = body_start
        for seg in table:
            partial += data[off : off + seg]
            off += seg
            if seg < 255:
                packets.append(partial)
                partial = b""
        pos = body_start + body_len
    if len(packets) < 2 or not packets[0].startswith(b"OpusHead"):
        raise ValueError("not an ogg opus stream")
    return packets[0], packets[2:]
