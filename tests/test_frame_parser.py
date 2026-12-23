import json
import unittest
import support
from skzp_control.frame_parser import FrameParser

class ParserTests(unittest.TestCase):
    def test_normal_fragmentation_is_not_logged(self):
        parser = FrameParser(65536)
        with self.assertNoLogs('skzp_control.frame_parser', level='DEBUG'):
            list(parser.feed(b'{"Token":"secret'))
            list(parser.feed(b' more'))
        self.assertGreater(parser.buffered_bytes, 0)
        self.assertEqual(list(parser.feed(b'"}')), [{"Token": "secret more"}])
        with self.assertNoLogs('skzp_control.frame_parser', level='DEBUG'):
            list(parser.feed(b'{'))

    def test_all_packet_boundaries(self):
        obj = {'FrameType': 'SkzpData', 'text': 'żółć } { " \\', 'nested': {'list': [1, {'x': 2}]}}
        raw = json.dumps(obj, ensure_ascii=False).encode()
        for split in range(len(raw) + 1):
            p = FrameParser(65536)
            self.assertEqual(list(p.feed(raw[:split])) + list(p.feed(raw[split:])), [obj])
        p = FrameParser(65536)
        self.assertEqual([x for b in raw for x in p.feed(bytes([b]))], [obj])

    def test_multiple_frames_and_noise(self):
        p = FrameParser(20)
        self.assertEqual(list(p.feed(b'noise\r\n{} {"a":1}{"b":2}\n')), [{}, {'a':1}, {'b':2}])
        self.assertEqual(list(p.feed(b'{}' * 100)), [{}] * 100)

    def test_exact_limit(self):
        self.assertEqual(list(FrameParser(7).feed(b'{"x":1}')), [{'x':1}])
        p = FrameParser(6)
        with self.assertRaisesRegex(ValueError, 'size limit'):
            list(p.feed(b'{"x":1}'))
        self.assertLessEqual(len(p._buffer), 6)

    def test_incomplete_and_noise_bounded(self):
        p = FrameParser(32)
        self.assertEqual(list(p.feed(b'x' * 100000)), [])
        self.assertEqual(len(p._buffer), 0)
        with self.assertRaisesRegex(ValueError, 'size limit'):
            list(p.feed(b'{"x":"' + b'x' * 100000))
        self.assertLessEqual(len(p._buffer), 32)

    def test_invalid_frames_are_skipped_and_logged_without_content(self):
        for raw in (b'{"Token": SECRET}', b'{"x":"\xff"}', b'{"x": [1,]}'):
            with self.subTest(raw=raw):
                parser = FrameParser(65536)
                with self.assertLogs("skzp_control.frame_parser", level="DEBUG") as logs:
                    frames = list(parser.feed(raw + b'{"x":1}'))
                self.assertEqual(frames, [{"x": 1}])
                self.assertEqual(parser.buffered_bytes, 0)
                self.assertEqual(len(logs.records), 1)
                self.assertIn("invalid JSON or UTF-8", logs.records[0].getMessage())
                self.assertNotIn("SECRET", logs.records[0].getMessage())

    def test_recovers_after_truncated_frame_or_lost_quote(self):
        frames = [{"FrameType": "SkzpData", "x": str(number)} for number in range(3)]
        damaged_frames = {
            "ucięta po przecinku": b'{"a":"1","b":"2",',
            "ucięta po wartości": b'{"a":"1","b":"2"',
            "ucięta po dwukropku": b'{"a":"1","b":',
            "ucięta w tekście": b'{"a":"1","b":"2',
            "ucięta w tablicy": b'{"a":[{"b":"2"},',
            "brak otwierającego cudzysłowu klucza": b'{"a":"1",b":"2","c":"3"}',
            "brak zamykającego cudzysłowu klucza": b'{"a":"1","b:"2","c":"3"}',
            "brak otwierającego cudzysłowu wartości": b'{"a":"1","b":2","c":"3"}',
            "brak zamykającego cudzysłowu wartości": b'{"a":"1","b":"2,"c":"3"}',
            "brak ostatniego cudzysłowu": b'{"a":"1","b":"2}',
        }
        for separator in (b"\r\n", b"\n", b""):
            for name, damaged in damaged_frames.items():
                with self.subTest(name=name, separator=separator):
                    parser = FrameParser(65536)
                    raw = separator.join(
                        [damaged, *(json.dumps(frame).encode() for frame in frames)]
                    )
                    received = [frame for byte in raw for frame in parser.feed(bytes([byte]))]
                    # Pierwsza ramka może przepaść razem z uszkodzoną.
                    self.assertEqual(received[-2:], frames[-2:])
                    self.assertTrue(all(frame in frames for frame in received))
                    self.assertEqual(parser.buffered_bytes, 0)

    def test_keeps_next_frame_after_frame_cut_after_comma(self):
        frames = [{"FrameType": "SkzpData", "x": str(number)} for number in range(2)]
        for separator in (b"\r\n", b""):
            with self.subTest(separator=separator):
                raw = separator.join([b'{"a":"1","b":"2",', *(json.dumps(frame).encode() for frame in frames)])
                self.assertEqual(list(FrameParser(65536).feed(raw)), frames)

    def test_keeps_next_frame_wherever_previous_was_cut(self):
        frame = {"DevId": "1", "FrameType": "SkzpData", "DHWMode": "Stop", "x": "-4"}
        raw = json.dumps(frame, separators=(",", ":")).encode()
        for separator in (b"\r\n", b"\n", b""):
            for cut in range(1, len(raw)):
                with self.subTest(separator=separator, cut=cut):
                    data = raw[:cut] + separator + raw + separator + raw
                    whole = list(FrameParser(65536).feed(data))
                    parser = FrameParser(65536)
                    split = [item for byte in data for item in parser.feed(bytes([byte]))]
                    self.assertEqual(whole, [frame, frame])
                    self.assertEqual(split, whole)

    def test_fragments_of_damaged_frame_are_not_returned(self):
        frame = {"FrameType": "SkzpData"}
        raw = b'{"a":[{"b":"2"},{"c":"3"},' + json.dumps(frame).encode() * 2
        self.assertEqual(list(FrameParser(65536).feed(raw)), [frame, frame])

    def test_recovery_attempts_are_limited(self):
        raw = b'{"a":[' * 5000 + b'}' + b'{"x":1}'
        with self.assertLogs("skzp_control.frame_parser", level="DEBUG") as logs:
            self.assertEqual(list(FrameParser(65536).feed(raw)), [{"x": 1}])
        self.assertLess(len(logs.records), 12)

    def test_rejects_mismatched_closing_bracket(self):
        frame = {"FrameType": "SkzpData"}
        raw = b'{"a":["1"}\r\n' + json.dumps(frame).encode()
        self.assertEqual(list(FrameParser(65536).feed(raw)), [frame])

    def test_accepts_formatted_json(self):
        obj = {"a": [{"b": "1"}, {"c": ["2", {"d": "\n\t\""}]}], "e": {"f": None, "g": {}}, "h": [1.5, True]}
        raw = json.dumps(obj, indent=2).replace("\n", "\r\n").encode()
        self.assertEqual(list(FrameParser(65536).feed(raw)), [obj])
