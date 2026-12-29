# Papertrail 论文检索与阅读助手

基于 [arxiv-mcp-server](https://github.com/blazickjp/arxiv-mcp-server) 二次开发的本地论文助手。用户在网页提问，DeepSeek 按需调用论文搜索或摘要工具，页面显示回答、arXiv 来源及工具调用记录。

## 运行示例

在网页中询问「帮我找找 DecHOI 这篇论文讲了什么」，左侧显示基于摘要的回答，右侧列出实际取得的 arXiv 来源和论文编号。

[![Papertrail 的 DecHOI 回答与 arXiv 来源卡片](docs/images/dechoi-demo.png)](docs/images/dechoi-demo.png)

*展示图基于实际运行截图，经 AI 整理画面。* [查看原始截图](docs/images/dechoi-original.png)

## 二次开发内容

- 用 Starlette 提供本地网页和聊天接口，展示来源、执行记录并支持 Markdown 导出。
- 通过 MCP Python SDK 的 stdio 传输发现论文工具，将工具定义转换为 DeepSeek 接受的格式。
- 后端校验参数、限制调用次数和超时，按 `tool_call_id` 回传结果。失败时由诊断编号关联网页提示与脱敏日志。

arXiv 检索和摘要由上游工具提供。当前网页开放 `search_papers` 和 `get_abstract`，回答依据为取得的摘要或元数据。

| 文件 | 作用 |
| --- | --- |
| [research_web/app.py](research_web/app.py) | 本地网页、聊天 API 和事件回传 |
| [research_web/agent.py](research_web/agent.py) | DeepSeek 调用、MCP 工具发现和执行循环 |
| [src/arxiv_mcp_server](src/arxiv_mcp_server) | 上游论文 MCP 服务及工具实现 |

## 本地运行

在已激活的 Python 3.11 或更高版本环境中，从仓库根目录执行。以下为 Windows Miniconda Prompt / CMD 命令。

```bat
python -m pip install -e ".[test]"
if not exist .env copy .env.example .env
set "PYTHONPATH=%CD%\src"
python -m research_web
```

在本地 `.env` 填写 DeepSeek API Key 后，打开 http://127.0.0.1:8765。配置在启动时读取，修改后需重启。显式设置 `PYTHONPATH` 可以避免部分 Windows 环境下中文源码路径的可编辑安装问题。

## 验证

以 DecHOI 的论文检索为真实试用案例。网页完成过 DeepSeek 多轮工具调用，并显示带 arXiv 来源的摘要回答。

```bat
python -m pytest tests/tools/test_search.py -q -o addopts=""
python -m unittest research_web.test_diagnostics research_web.test_agent -v
```

本仓库保留搜索模块与网页客户端的定向测试。上游介绍见 [README.upstream.md](README.upstream.md)。本项目保留 Apache-2.0 [许可证](LICENSE)，二次开发的网页与客户端主要位于 `research_web/`。
