import hashlib
import io
from pathlib import Path
import runpy
import unittest


PROFILE = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                             "recovery/group-kindle-replay.py"))
KEY = hashlib.sha256(b"fixture").hexdigest()


class KindleRecovery(unittest.TestCase):
    def test_order_independent(self):
        digest = PROFILE["inbox_digest"]
        first = digest([(KEY, io.BytesIO(b"a")), ("0" * 64, io.BytesIO(b"b"))])
        second = digest([("0" * 64, io.BytesIO(b"b")), (KEY, io.BytesIO(b"a"))])
        self.assertEqual(first, second)
        self.assertNotEqual(first, digest([(KEY, io.BytesIO(b"a"))]))

    def test_duplicate_rejected(self):
        self.assertRaises(ValueError, PROFILE["inbox_digest"], [(KEY, io.BytesIO())] * 2)

    def test_independent_producer_required(self):
        from unittest.mock import Mock

        rules = Mock()
        rules.require.side_effect = self.assertTrue
        row = dict(inbox=KEY, producer_inbox=KEY, producer_receipt=KEY,
                   unfinished=[], triggers=KEY, registry=KEY, tome=KEY, deliveries={})
        verify = PROFILE["verify_roundtrip"]
        with self.assertRaises(AssertionError):
            verify(rules, row, row.copy(), producer_receipt="0" * 64, producer_inbox=KEY)
