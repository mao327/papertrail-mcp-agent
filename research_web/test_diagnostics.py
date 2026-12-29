# Regression checks for safe operational diagnostics; no .env/network/service startup.
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from research_web.app import app


class DiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def test_unexpected_error_is_logged_without_sensitive_text(self):
        async def broken_agent(*args):
            raise RuntimeError("sk-private-dummy HiddenThought user question")

        with patch("research_web.app.run_agent", broken_agent):
            with self.assertLogs("uvicorn.error", level="INFO") as captured:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
                    response = await client.post("/api/chat", json={"message": "private question"})
        logs = "\n".join(captured.output)
        self.assertIn("RuntimeError", logs)
        self.assertIn("task=", logs)
        self.assertNotIn("sk-private-dummy", logs)
        self.assertNotIn("HiddenThought", logs)
        self.assertNotIn("private question", logs)
        events = [__import__("json").loads(line) for line in response.text.splitlines()]
        self.assertTrue(events[0].get("diagnostic_id"))
        self.assertTrue(events[0].get("stage"))


class KeyFormatTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_ascii_or_whitespace_key_rejected_before_http(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from research_web import agent

        async def build_response(url, **kwargs):
            # Build the same HTTP header as production, but never send a request.
            request = httpx.Request("POST", url, headers=kwargs["headers"])
            return httpx.Response(200, request=request, json={
                "choices": [{"message": {"role": "assistant", "content": "test"}}]})

        for value in ["在这里填写真实密钥", "sk-test\u200bvalue", "sk-test value", "sk-test\nvalue"]:
            client = SimpleNamespace(post=AsyncMock(side_effect=build_response))
            with self.subTest(value_kind="synthetic invalid credential"):
                with self.assertRaises(agent.AgentError) as captured:
                    await agent.request_model(client, value, [], [], True)
                self.assertEqual(captured.exception.code, "invalid_key_format")
                self.assertNotIn(value, str(captured.exception))
                client.post.assert_not_called()

    async def test_invalid_key_stops_before_mcp_start(self):
        from research_web import agent
        with patch.dict(agent.os.environ, {"DEEPSEEK_API_KEY": "这里只是测试占位文字"}), \
             patch.object(agent, "stdio_client") as stdio:
            with self.assertRaises(agent.AgentError) as captured:
                await agent.run_agent("test", [], AsyncMock())
            self.assertEqual(captured.exception.code, "invalid_key_format")
            stdio.assert_not_called()


if __name__ == "__main__":
    unittest.main()
