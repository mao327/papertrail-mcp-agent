# Offline checks only: model and MCP are replaced; no API Key/network/server startup.
import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import httpx
from . import agent
from .app import app, clean_input, public_error

SEARCH_SCHEMA = {"type": "object", "properties": {
    "query": {"type": "string"}, "max_results": {"type": "integer"},
    "abstract_mode": {"enum": ["none", "snippet", "full"]},
    "start": {"type": "integer", "minimum": 0}}, "required": ["query"], "additionalProperties": False}
CATALOG = {
    "search_papers": NS(name="search_papers", description="search", inputSchema=SEARCH_SCHEMA),
    "get_abstract": NS(name="get_abstract", description="abstract", inputSchema={
        "type": "object", "properties": {"paper_id": {"type": "string"}},
        "required": ["paper_id"], "additionalProperties": False}),
}
PAPER = {"id": "2411.13753", "title": "TEST FIXTURE (not a live paper)",
         "abstract": "Mock abstract… [truncated]", "authors": ["Mock Author"]}
PAYLOAD = {"returned": 1, "papers": [PAPER], "total_results": 1}
def result(payload, error=False):
    return NS(isError=error, content=[NS(type="text", text=json.dumps(payload))])
def tool_call(name="search_papers", arguments=None, call_id="call_1"):
    return {"id": call_id, "type": "function", "function": {
        "name": name, "arguments": json.dumps(arguments or {"query": "test", "max_results": 2})}}

@asynccontextmanager
async def fake_stdio(*args, **kwargs):
    yield None, None


@asynccontextmanager
async def fake_http(*args, **kwargs):
    yield None


class FakeSession:
    def __init__(self):
        self.initialize = AsyncMock()
        self.list_tools = AsyncMock(return_value=NS(tools=list(CATALOG.values())))
        self.call_tool = AsyncMock(return_value=result(PAYLOAD))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


class ArgumentTests(unittest.TestCase):
    def test_schema_and_client_bounds(self):
        for raw in ['{', '[]', '{"query":"x","max_results":-1}',
                    '{"query":"x","max_results":11}', '{"query":"x","extra":1}',
                    '{"query":""}', '{"query":"x","max_results":true}']:
            args, error = agent.validate_arguments("search_papers", raw, CATALOG)
            self.assertIsNone(args)
            self.assertEqual(error["code"], "invalid_arguments")

    def test_unknown_tool_and_safe_defaults(self):
        _, error = agent.validate_arguments("download_paper", "{}", CATALOG)
        self.assertEqual(error["code"], "unknown_tool")
        args, error = agent.validate_arguments("search_papers", '{"query":"x"}', CATALOG)
        self.assertIsNone(error)
        self.assertEqual(args["max_results"], 5)

    def test_native_adapter_and_verified_source_links(self):
        native = agent.adapt_tools(list(CATALOG.values()))
        self.assertEqual(native[0]["function"]["parameters"], SEARCH_SCHEMA)
        sources = agent.extract_sources(PAYLOAD, "search_papers")
        self.assertEqual(sources[0]["url"], "https://arxiv.org/abs/2411.13753")
        self.assertEqual(sources[0]["kind"], "摘要片段")
        self.assertEqual(agent.extract_sources({"papers":[{"id":"../../env","title":"bad"}]}, "search_papers"), [])

    def test_browser_cannot_inject_system_or_tool_history(self):
        for role in ["system", "tool"]:
            with self.assertRaises(ValueError):
                clean_input({"message":"x","history":[{"role":role,"content":"bad"}]})

    def test_grouped_errors_do_not_expose_raw_text(self):
        e = ExceptionGroup("secret", [agent.AgentError("model_auth", "safe")])
        self.assertEqual(public_error(e), {"code":"model_auth","message":"safe"})
        self.assertNotIn("secret", str(public_error(RuntimeError("secret"))))


class LoopTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, messages, session=None):
        session = session or FakeSession()
        events = []
        async def emit(kind, data):
            events.append((kind, data))
        model = AsyncMock(side_effect=messages)
        with patch.dict(agent.os.environ, {"DEEPSEEK_API_KEY":"unit-test-not-real"}, clear=True), \
             patch.object(agent, "stdio_client", fake_stdio), \
             patch.object(agent, "child_parameters", return_value=None), \
             patch.object(agent, "ClientSession", return_value=session), \
             patch.object(agent, "request_model", model), \
             patch.object(agent.httpx, "AsyncClient", fake_http):
            await agent.run_agent("test question", [], emit)
        return session, model, events

    async def test_direct_answer_uses_no_tool(self):
        session, _, events = await self.exercise([{"role":"assistant","content":"hello"}])
        session.call_tool.assert_not_called()
        self.assertEqual(events[-1][0], "answer")

    async def test_two_calls_sequential_and_ids_preserved(self):
        calls = [tool_call(call_id="a"), tool_call("get_abstract", {"paper_id":"2411.13753"}, "b")]
        session, model, events = await self.exercise([
            {"role":"assistant","content":None,"tool_calls":calls,"reasoning_content":"not logged"},
            {"role":"assistant","content":"summary"}])
        self.assertEqual([c.args[0] for c in session.call_tool.call_args_list],
                         ["search_papers","get_abstract"])
        sent = model.call_args.args[2]
        self.assertEqual([m["tool_call_id"] for m in sent if m["role"]=="tool"], ["a","b"])
        self.assertFalse(any("reasoning_content" in m for m in sent))
        self.assertTrue(any(k=="sources" for k,_ in events))

    async def test_bad_parameters_are_returned_for_model_correction(self):
        session, model, events = await self.exercise([
            {"role":"assistant","content":None,"tool_calls":[tool_call(arguments={"query":"x","max_results":99})]},
            {"role":"assistant","content":None,"tool_calls":[tool_call(arguments={"query":"x","max_results":1},call_id="b")]},
            {"role":"assistant","content":"fixed"}])
        self.assertEqual(session.call_tool.await_count, 1)
        self.assertTrue(any(k=="tool_error" for k,_ in events))

    async def test_model_call_limit_forces_final_answer(self):
        outputs = [{"role":"assistant","content":None,
                    "tool_calls":[tool_call(call_id=str(i))]} for i in range(agent.MAX_CALLS)]
        outputs.append({"role":"assistant","content":"done"})
        session, model, _ = await self.exercise(outputs)
        self.assertEqual(session.call_tool.await_count, agent.MAX_CALLS)
        self.assertFalse(model.call_args.args[-1])

    async def test_rate_limit_and_empty_results_differ(self):
        session = FakeSession()
        session.call_tool.return_value = result({"status":"rate_limited"})
        payload = await agent.execute_tool(session, "search_papers", {"query":"x"})
        self.assertEqual(payload["status"],"rate_limited")
        session.call_tool.return_value = result({"returned":0,"papers":[]})
        payload = await agent.execute_tool(session, "search_papers", {"query":"x"})
        self.assertEqual(payload["returned"],0)
        self.assertNotIn("status",payload)

    async def test_model_auth_failure_not_retried_or_leaked(self):
        client = NS(post=AsyncMock(return_value=httpx.Response(401, text="do not expose secret")))
        with self.assertRaises(agent.AgentError) as error:
            await agent.request_model(client,"dummy",[],[],True)
        self.assertEqual(error.exception.code,"model_auth")
        self.assertNotIn("secret",str(error.exception))
        self.assertEqual(client.post.await_count,1)

    async def test_asgi_static_and_partial_sources_survive_failure(self):
        async def failing_agent(question, history, emit):
            await emit("sources", {"items":agent.extract_sources(PAYLOAD,"search_papers")})
            raise agent.AgentError("model_timeout","simulated timeout")
        # ASGI 内存内请求，不监听端口、不启动服务、不调用真实模型。
        with patch("research_web.app.run_agent", failing_agent):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://testserver") as client:
                page=await client.get("/")
                self.assertEqual(page.status_code,200)
                response=await client.post("/api/chat",json={"message":"x"})
                events=[json.loads(line) for line in response.text.splitlines()]
                self.assertEqual([e["type"] for e in events],["sources","error","done"])
                self.assertFalse(app.state.busy)
                response=await client.post("/api/chat",json={"message":"x"},headers={"Origin":"https://evil.example"})
                self.assertEqual(response.status_code,403)


if __name__ == "__main__":
    unittest.main()
