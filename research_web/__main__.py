# Modified 2026-12-08: explicitly load the project .env for this web entry only.
# 只有用户启动网页时才读取固定位置的 .env；导入测试模块不会读取密钥文件。
from pathlib import Path

from dotenv import load_dotenv
import uvicorn

ROOT = Path(__file__).resolve().parents[1]


def main():
    # 已有终端环境变量优先；不要搜索父目录的其他 .env。
    load_dotenv(dotenv_path=ROOT / ".env", override=False)
    uvicorn.run("research_web.app:app", host="127.0.0.1", port=8765, access_log=False)


if __name__ == "__main__":
    main()
