# Added 2026-12-08: safe stage diagnostics. Apache-2.0; see ../LICENSE.
# 不记录异常原文、局部变量、请求/响应内容；只记阶段、类型和栈位置。
import logging
import re
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from uuid import uuid4

logger = logging.getLogger("uvicorn.error")
TASK_ID = ContextVar("research_task_id", default="standalone")
STAGE = ContextVar("research_stage", default="starting")
STAGE_LABELS = {
    "starting": "准备任务", "mcp_start": "启动 MCP 子进程",
    "mcp_initialize": "MCP 握手", "mcp_discovery": "发现工具",
    "model_client": "创建模型 HTTPS 连接", "model_request": "请求 DeepSeek",
    "tool_call": "执行论文工具", "completed": "任务完成",
}


@contextmanager
def task_diagnostics():
    token_id = TASK_ID.set(uuid4().hex[:8])
    token_stage = STAGE.set("starting")
    logger.info("task=%s stage=starting", TASK_ID.get())
    try:
        yield TASK_ID.get()
    finally:
        TASK_ID.reset(token_id)
        STAGE.reset(token_stage)


def mark_stage(stage):
    STAGE.set(stage)
    logger.info("task=%s stage=%s", TASK_ID.get(), stage)


def log_exception(exc):
    # ExceptionGroup 与 cause 均可能携带真实原因；循环和条目数有界。
    stack, seen, count = [exc], set(), 0
    while stack and count < 12:
        item = stack.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        count += 1
        locations = []
        tb = item.__traceback__
        while tb:
            locations.append(f"{Path(tb.tb_frame.f_code.co_filename).name}:{tb.tb_lineno}")
            tb = tb.tb_next
        errno = getattr(item, "errno", None)
        logger.error("task=%s stage=%s type=%s errno=%s frames=%s",
                     TASK_ID.get(), STAGE.get(), type(item).__name__,
                     errno if isinstance(errno, int) else "-", " > ".join(locations[-6:]) or "-")
        stack.extend(getattr(item, "exceptions", []))
        cause = item.__cause__ or item.__context__
        if cause is not None:
            stack.append(cause)


@contextmanager
def capture_mcp_stderr():
    directory = Path(__file__).resolve().parent / ".runtime" / "tmp"
    directory.mkdir(parents=True, exist_ok=True)
    # MCP 子进程不持有模型 Key。stderr 仅临时捕获，关闭即删除，绝不原样打印。
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace", dir=directory) as stream:
        try:
            yield stream
        except BaseException:
            stream.flush()
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - 12000))
            text = stream.read()
            kinds = re.findall(r"(?m)^([A-Za-z_][\w.]*(?:Error|Exception)):", text)
            frames = re.findall(r'File "([^"]+)", line (\d+)', text)
            safe_frames = " > ".join(f"{Path(name).name}:{line}" for name, line in frames[-6:])
            missing = re.findall(r"No module named '(arxiv_mcp_server|mcp|httpx|arxiv|jsonschema|pydantic|starlette)'", text)
            logger.error("task=%s stage=%s child_error_types=%s child_frames=%s missing_module=%s",
                         TASK_ID.get(), STAGE.get(), ",".join(kinds[-4:]) or "-",
                         safe_frames or "-", ",".join(missing) or "-")
            raise
