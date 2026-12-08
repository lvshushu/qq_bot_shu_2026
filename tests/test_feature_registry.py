# -*- coding: utf-8 -*-
import unittest

from core.feature_registry import FeatureRegistry, FeatureRoute, MessageContext


class FeatureRegistryTest(unittest.IsolatedAsyncioTestCase):
    def ctx(self, channel="group"):
        return MessageContext(data={}, config={}, chat_type=channel,
                              chat_id=1, user_id=2)

    async def test_priority_and_first_true(self):
        seen = []

        async def first(_ctx):
            seen.append("first")
            return False

        async def second(_ctx):
            seen.append("second")
            return True

        async def third(_ctx):
            seen.append("third")
            return True

        reg = FeatureRegistry()
        reg.register(FeatureRoute("third", 30, third))
        reg.register(FeatureRoute("first", 10, first))
        reg.register(FeatureRoute("second", 20, second))
        handled, name = await reg.dispatch(self.ctx())
        self.assertTrue(handled)
        self.assertEqual(name, "second")
        self.assertEqual(seen, ["first", "second"])

    async def test_channel_and_enabled(self):
        called = []

        async def handler(_ctx):
            called.append(True)
            return True

        reg = FeatureRegistry()
        reg.register(FeatureRoute("group_only", 10, handler,
                                  channels=("group",)))
        reg.register(FeatureRoute("disabled", 20, handler,
                                  enabled=lambda _ctx: False))
        handled, name = await reg.dispatch(self.ctx("private"))
        self.assertFalse(handled)
        self.assertIsNone(name)
        self.assertEqual(called, [])

        handled, name = await reg.dispatch(self.ctx("group"))
        self.assertTrue(handled)
        self.assertEqual(name, "group_only")


if __name__ == "__main__":
    unittest.main()
