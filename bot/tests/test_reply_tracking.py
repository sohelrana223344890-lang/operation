import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import events


class ReplyTrackingTest(unittest.TestCase):
    def test_reply_uses_single_quoted_code(self):
        with tempfile.TemporaryDirectory() as folder:
            env = {"DATABASE_PATH": str(Path(folder) / "t.db"), "GEMINI_API_KEY": ""}
            with patch.dict("os.environ", env):
                base = {"source_chat_id": "g", "received_at": "2026-12-30T10:00:00+06:00"}
                send = lambda key, text, quoted: events.record(
                    {**base, "source_message_id": key, "text": text, "quoted_text": quoted})
                self.assertEqual(send("1", "work done", "CTG0074 TT down"), 1)
                self.assertEqual(send("2", "work done", "CTG0074 CTG0080"), 0)  # অস্পষ্ট
                self.assertEqual(send("3", "work done", ""), 0)
                self.assertEqual(send("4", "still down", "CTG0074"), 0)
                self.assertEqual(events.episodes()[0]["code"], "CTG0074")


if __name__ == "__main__":
    unittest.main()
