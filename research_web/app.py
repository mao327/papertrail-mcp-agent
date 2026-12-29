# Added 2026-12-08: loopback-only API. Apache-2.0; see ../LICENSE.
import asyncio
import json
from contextlib import suppress
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .agent import AgentError, MODEL, run_agent
from .diagnostics import STAGE, STAGE_LABELS, log_exception, task_diagnostics

STATIC = Path(__file__).parent / "static"


async def status(request):
    import os
    return JSONResponse({"key_configured": bool(os.getenv("DEEPSEEK_API_KEY", "").strip()),
        "model": MODEL, "tools": ["search_papers", "get_abstract"],
        "notes_available": False, "mode": "live"})


def clean_input(body):
    if not isinstance(body, dict):
        raise ValueError
    question, history = body.get("message"), body.get("history", [])
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 4000:
        raise ValueError
    if not isinstance(history, list) or len(history) > 12:
        raise ValueError
    clean = []
    for item in history:
        if (not isinstance(item, dict) or item.get("role") not in ("user", "assistant")
                or not isinstance(item.get("content"), str) or len(item["content"]) > 20000):
            raise ValueError
        clean.append({"role": item["role"], "content": item["content"]})
    if sum(len(i["content"]) for i in clean) > 40000:
        raise ValueError
    return question.strip(), clean


def public_error(exc):
    # MCP SDK 可用 ExceptionGroup 包装原异常；只提取我们自己的安全错误说明。
    if isinstance(exc, AgentError):
        return {"code": exc.code, "message": exc.message}
    if isinstance(exc, TimeoutError):
        return {"code": "task_timeout", "message": "任务超过 180 秒，已停止。已有来源仍保留。"}
    for child in getattr(exc, "exceptions", []):
        result = public_error(child)
        if result["code"] != "agent_failure":
            return result
    return {"code": "agent_failure", "message": "客户端或 MCP 连接异常，请确认环境和源码路径；已有来源仍保留。"}


async def chat(request):
    # 不开放 CORS。浏览器请求须来自同一个本地站点。
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.headers.get('host', '')}":
        return JSONResponse({"error": "不允许跨站请求。"}, status_code=403)
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        return JSONResponse({"error": "请发送 JSON。"}, status_code=415)
    try:
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 65536:
                return JSONResponse({"error": "消息过长，请开始新对话。"}, status_code=413)
        question, history = clean_input(json.loads(raw))
    except (ValueError, TypeError, UnicodeError):
        return JSONResponse({"error": "问题或对话格式不正确，请缩短内容后重试。"}, status_code=400)
    if request.app.state.busy:
        return JSONResponse({"error": "已有任务正在运行，请稍后再试。"}, status_code=429)
    request.app.state.busy = True

    async def stream():
        queue = asyncio.Queue()

        async def emit(kind, data):
            await queue.put({"type": kind, **data})

        async def worker():
            with task_diagnostics() as task_id:
                try:
                    await run_agent(question, history, emit)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log_exception(exc)
                    error = public_error(exc)
                    stage = STAGE.get()
                    label = STAGE_LABELS.get(stage, "执行任务")
                    if error["code"] == "agent_failure":
                        error["message"] = f"{label}阶段发生异常，请查看终端诊断。已有来源仍保留。"
                    error["message"] += f"（诊断编号：{task_id}）"
                    await emit("error", {**error, "stage": stage, "diagnostic_id": task_id})
                finally:
                    await queue.put(None)

        task = asyncio.create_task(worker())
        try:
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield json.dumps(event, ensure_ascii=False) + "\n"
            yield '{"type":"done"}\n'
        finally:
            task.cancel()
            try:
                with suppress(asyncio.CancelledError):
                    await task
            finally:
                request.app.state.busy = False

    return StreamingResponse(stream(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


app = Starlette(routes=[Route("/api/status", status), Route("/api/chat", chat, methods=["POST"]),
                        Mount("/", app=StaticFiles(directory=STATIC, html=True))])
app.state.busy = False  # 仅记录任务占用，不存储用户对话。
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
