import struct
import unittest

import oggopus

SILENCE_20MS = b"\xf8\xff\xfe"


class OggOpusTest(unittest.TestCase):
    def test_crc_matches_ogg_reference_check_value(self):
        self.assertEqual(oggopus.ogg_crc(b"123456789"), 0x89A1897F)

    def test_packet_duration_from_toc(self):
        cases = {
            bytes([31 << 3]): 960,
            bytes([16 << 3]): 120,
            bytes([(16 << 3) | 1]): 240,
            bytes([3 << 3]): 2880,
            bytes([13 << 3]): 960,
            bytes([(18 << 3) | 3, 6]): 6 * 480,
        }
        for pkt, samples in cases.items():
            self.assertEqual(oggopus.opus_packet_samples(pkt), samples, pkt.hex())
        for bad in (b"", bytes([(31 << 3) | 3]), bytes([(31 << 3) | 3, 0]), bytes([(31 << 3) | 3, 7])):
            with self.assertRaises(ValueError):
                oggopus.opus_packet_samples(bad)

    def test_roundtrip_preserves_packets_across_pages_and_lacing_edges(self):
        sizes = [3, 254, 255, 256, 510, 511, 600] + [40] * 200
        packets = [bytes([31 << 3]) + bytes([i % 251]) * (n - 1) for i, n in enumerate(sizes)]
        data, samples = oggopus.mux(packets, serial=7)
        head, got = oggopus.demux(data)
        self.assertEqual(got, packets)
        self.assertEqual(samples, 960 * len(packets))
        self.assertEqual(head[:8], b"OpusHead")
        self.assertEqual(struct.unpack_from("<H", head, 10)[0], oggopus.OPUS_PRE_SKIP)
        self.assertEqual(struct.unpack_from("<I", head, 12)[0], 16000)

    def test_page_flags_and_final_granule(self):
        packets = [SILENCE_20MS] * 120
        data, _ = oggopus.mux(packets, serial=1)
        pages = []
        pos = 0
        while pos < len(data):
            flags = data[pos + 5]
            granule = struct.unpack_from("<q", data, pos + 6)[0]
            nsegs = data[pos + 26]
            body = sum(data[pos + 27 : pos + 27 + nsegs])
            pages.append((flags, granule))
            pos += 27 + nsegs + body
        self.assertEqual(pages[0][0], 0x02)
        self.assertEqual(pages[-1][0], 0x04)
        self.assertEqual(pages[-1][1], oggopus.OPUS_PRE_SKIP + 120 * 960)
        self.assertGreater(len(pages), 3)

    def test_corrupted_page_is_rejected(self):
        data = bytearray(oggopus.mux([SILENCE_20MS] * 10, serial=3)[0])
        data[-1] ^= 0xFF
        with self.assertRaises(ValueError):
            oggopus.demux(bytes(data))

    def test_empty_input_is_rejected(self):
        with self.assertRaises(ValueError):
            oggopus.mux([])


if __name__ == "__main__":
    unittest.main()
