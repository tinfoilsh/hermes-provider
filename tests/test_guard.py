import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from tinfoil import AttestationError

import guard

ROUTER = "https://router.example.invalid:8443/"
CHAT = "gpt-oss-120b"
MESSAGES = [{"role": "user", "content": "test"}]


class GuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_sync_and_async_send_only_to_verified_host(self):
        events = []

        def send(request):
            self.assertEqual(request.headers["host"], "router.example.invalid:8443")
            self.assertEqual(str(request.url), ROUTER + "v1/chat/completions")
            self.assertIn(CHAT.encode(), request.read())
            events.append("sent")
            return httpx.Response(
                200, stream=httpx.ByteStream(b'{"choices":[]}'), headers={"Content-Type": "application/json"}
            )

        with httpx.Client(transport=httpx.MockTransport(send)) as transport:
            router = SimpleNamespace(
                base_url=ROUTER, http_client=transport, ensure_verified=lambda: events.append("verified")
            )
            with (
                patch.object(guard, "GUARD", guard.Guard()),
                patch.object(guard, "RouterHTTPClient", return_value=router),
            ):
                with guard.make_client(api_key="test", max_retries=0) as client:
                    client.chat.completions.create(model=CHAT, messages=MESSAGES)
                async with guard.make_async_client(api_key="test", max_retries=0) as client:
                    await client.chat.completions.create(model=CHAT, messages=MESSAGES)
        self.assertEqual(events, ["verified", "sent", "verified", "sent"])

    async def test_refusal_blocks_both_clients_until_reverification(self):
        with (
            patch.object(guard, "GUARD", guard.Guard()),
            patch.object(guard, "RouterHTTPClient", side_effect=AttestationError("rejected")) as verify,
        ):
            with guard.make_client(api_key="test") as client, self.assertRaises(guard.TinfoilRefused):
                client.chat.completions.create(model=CHAT, messages=MESSAGES)
            async with guard.make_async_client(api_key="test") as client:
                with self.assertRaises(guard.TinfoilRefused):
                    await client.chat.completions.create(model=CHAT, messages=MESSAGES)
            self.assertFalse(guard.GUARD.status()["verified"])
            self.assertEqual(verify.call_count, 1)
