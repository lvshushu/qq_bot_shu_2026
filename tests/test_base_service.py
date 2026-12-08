# -*- coding: utf-8 -*-
import os
import tempfile
import unittest

from services.base_service import BaseService


class BaseServiceTest(unittest.TestCase):
    def test_message_chain(self):
        bs = BaseService()
        chain = bs.message_chain_make("hi")
        bs.message_chain_add_at(chain, 10001)
        bs.message_chain_add_text(chain, " there")
        bs.message_chain_add_image(chain, "file:///x.png", summary="s")
        self.assertEqual([x["type"] for x in chain],
                         ["text", "at", "text", "image"])
        self.assertEqual(chain[-1]["data"]["summary"], "s")
        self.assertEqual(bs.send_timeout_sec, 15)

    def test_config_cache_isolation(self):
        bs = BaseService()
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "x.json")
            bs.save_data({"a": 1}, path)
            data = bs.read_data(path)
            data["a"] = 99
            self.assertEqual(bs.read_data(path)["a"], 1)
            bs.save_data({"a": 2}, path)
            self.assertEqual(bs.read_data(path)["a"], 2)


if __name__ == "__main__":
    unittest.main()
