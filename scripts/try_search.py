import asyncio
import json

from arxiv_mcp_server.tools.search import handle_search


async def main():
    # 传给搜索工具的参数：搜索关键词，最多两篇，返回摘要片段。
    arguments = {
        "query": "Gaussian Splatting",
        "max_results": 2,
        "abstract_mode": "snippet",
    }

    # 调用真正的搜索函数，这次没有模拟网络响应。
    contents = await handle_search(arguments)

    # 工具返回 TextContent 列表；每条的 text 中装着 JSON 字符串。
    for content in contents:
        data = json.loads(content.text)
        print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
