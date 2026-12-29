# Modified 2026-12-07: Chinese learning comments only; upstream logic unchanged.
# 修改说明：仅增加中文学习注释；保留上游代码、声明与项目 Apache-2.0 LICENSE。
# 模块作用：集中定义默认配置，并管理共享 arxiv.Client 的创建和关闭。
# 输入主要是 Settings(...) 初始化参数、进程环境变量及 --storage-path 命令行参数；
# 输出是配置对象、存储 Path 或 HTTP 客户端。建议先看 Settings，再看 STORAGE_PATH，最后看客户端。
# model_config 只有 extra="allow"，未配置 env_file；src 中也未发现 load_dotenv 调用。
# 仅把 .env 放在项目目录不会由这里自动读取；依赖中有 python-dotenv 也不等于启用读取。
# 不要将真实密钥写进注释或日志；DeepSeek Agent 客户端是后续拟新增能力，此处尚未实现。
"""Configuration settings for the arXiv MCP server."""

import sys
from importlib import import_module
from importlib.metadata import version, PackageNotFoundError
from pydantic_settings import BaseSettings, SettingsConfigDict
from pathlib import Path
import logging
import requests


# 导入时先找打包的 _bundle_version，再查已安装发行包元数据，找不到回退 0.0.0。
# 它不会直接读取 pyproject.toml 的 0.8.2；源码版本与运行时显示版本可能因此不同。
def _resolve_package_version() -> str:
    """Resolve the bundled version first, then installed package metadata."""
    try:
        bundle_version = import_module("._bundle_version", package=__package__)
    except ImportError:
        try:
            return version("arxiv-mcp-server")
        except PackageNotFoundError:
            return "0.0.0"
    return bundle_version.VERSION


_PACKAGE_VERSION = _resolve_package_version()

logger = logging.getLogger(__name__)

# Lazy shared arxiv client — created on first use, not at import time
_arxiv_client = None


# 供其他需要 arxiv 包的工具调用；search.py 的原始 HTTP 检索不使用此客户端。
# 未传重试数时复用进程共享对象；传重试数时另建客户端，不覆盖共享对象。
def get_arxiv_client(num_retries=None):
    """Return an arxiv.Client with appropriate timeouts and connection settings.

    Args:
        num_retries: Override the number of retries. If None, uses the shared
                     process-wide client with default retries. If an integer,
                     creates a new client with that retry count (use 0 for
                     minimal retries to avoid prolonging 406 IP blocks).

    Callers that need a particular page size must set it while holding the
    shared arXiv request gate. This preserves one requests.Session without
    allowing concurrent searches to race over client configuration.
    """
    global _arxiv_client

    # If num_retries is specified, create a new client with that setting
    if num_retries is not None:
        import arxiv

        client = arxiv.Client(num_retries=num_retries, delay_seconds=3.0)
    # Otherwise use the shared client
    elif _arxiv_client is None:
        import arxiv

        client = arxiv.Client()
        _arxiv_client = client
    else:
        return _arxiv_client

    # The upstream arxiv package issues HTTP requests through a
    # requests.Session with no timeout (arxiv.Client._session.get),
    # so a connection that silently stops responding (a "black hole":
    # the peer never answers again, no FIN/RST — root cause unknown,
    # see issue) blocks forever inside ARXIV_RATE_LIMITER's
    # process-wide lock, wedging every subsequent search until the
    # server is restarted.
    #
    # 1. Inject connect/read timeouts so such a request fails within
    #    ~35s, the lock is released, and later calls recover.
    # 2. Disable keep-alive connection reuse so a pooled connection
    #    can never be reused after going stale (urllib3's stale check
    #    only verifies the socket object exists, not that the peer is
    #    still reachable).
    #
    # Only patch a real requests.Session; tests may substitute a mock
    # client without one.
    session = getattr(client, "_session", None)
    if isinstance(session, requests.Session):
        _orig_get = session.get
        settings = Settings()

        # 包装 requests.Session.get：kwargs 是额外关键字参数字典，
        # setdefault 在没传 timeout 时补连接/读取超时，保留调用方显式值，再调用原来的 get。
        # 下方关闭连接复用是上游针对失效连接的处理，不保证所有网络故障都能恢复。
        def _get_with_timeout(url, **kwargs):
            kwargs.setdefault(
                "timeout",
                (
                    float(settings.ARXIV_CONNECT_TIMEOUT),
                    float(settings.get_request_timeout()),
                ),
            )
            return _orig_get(url, **kwargs)

        session.get = _get_with_timeout
        # requests' default headers already include 'Connection: keep-alive',
        # so setdefault would be a no-op; assign directly.
        session.headers["Connection"] = "close"

    return client


# 由服务退出逻辑调用：关闭共享 session 并清空引用，不负责关闭所有临时新建客户端。
def close_arxiv_client() -> None:
    """Close the shared HTTP session and clear the process-wide client."""
    global _arxiv_client
    if _arxiv_client is None:
        return
    session = getattr(_arxiv_client, "_session", None)
    close = getattr(session, "close", None)
    if callable(close):
        close()
    _arxiv_client = None


# Pydantic Settings 将初始化参数、环境变量等来源转换为带类型配置，未提供时用默认值。
# 通常显式初始化参数优先于环境变量，环境变量优先于默认值；没有自定义变量名前缀。
# extra="allow" 允许额外字段，不表示自动读取 .env；配置来源与密钥文件读取是两回事。
class Settings(BaseSettings):
    """Server configuration settings."""

    APP_NAME: str = "arxiv-mcp-server"
    APP_VERSION: str = _PACKAGE_VERSION
    # 服务端默认数量上限；默认请求 5 篇在 search.py 里定义。
    MAX_RESULTS: int = 50
    BATCH_SIZE: int = 20
    REQUEST_TIMEOUT: int = 60  # Deprecated: use ARXIV_REQUEST_TIMEOUT
    ARXIV_REQUEST_TIMEOUT: int = 30
    ARXIV_CONNECT_TIMEOUT: int = 10
    ARXIV_MAX_RETRIES: int = 2
    ARXIV_HTTP_406_MAX_RETRIES: int = 1
    ARXIV_INITIAL_BACKOFF: float = 2.0
    ARXIV_MAX_BACKOFF: float = 30.0
    ARXIV_MAX_TOTAL_TIME: int = 50
    TRANSPORT: str = "stdio"
    HOST: str = "127.0.0.1"
    PORT: int = 8000
    ALLOWED_HOSTS: str = ""
    ALLOWED_ORIGINS: str = ""
    SEMANTIC_SCHOLAR_API_KEY: str = ""
    model_config = SettingsConfigDict(extra="allow")

    # Pydantic 初始化对象后调用，修正列出的非正超时/退避值，并避免重复打印警告。
    # 只处理这些字段，不是所有配置都已有范围校验。
    def model_post_init(self, __context) -> None:
        """Validate timeout settings after initialization."""
        # Only log validation warnings once per process
        if not hasattr(Settings, "_validation_logged"):
            Settings._validation_logged = False

        if Settings._validation_logged:
            # Still validate but don't log again
            if self.ARXIV_REQUEST_TIMEOUT <= 0:
                self.ARXIV_REQUEST_TIMEOUT = 30
            if self.ARXIV_CONNECT_TIMEOUT <= 0:
                self.ARXIV_CONNECT_TIMEOUT = 10
            if self.ARXIV_MAX_TOTAL_TIME <= 0:
                self.ARXIV_MAX_TOTAL_TIME = 50
            if self.ARXIV_MAX_BACKOFF <= 0:
                self.ARXIV_MAX_BACKOFF = 30.0
            return

        Settings._validation_logged = True

        # Validate positive timeouts
        if self.ARXIV_REQUEST_TIMEOUT <= 0:
            logger.warning(
                f"ARXIV_REQUEST_TIMEOUT must be positive (got {self.ARXIV_REQUEST_TIMEOUT}), using default 30"
            )
            self.ARXIV_REQUEST_TIMEOUT = 30
        if self.ARXIV_CONNECT_TIMEOUT <= 0:
            logger.warning(
                f"ARXIV_CONNECT_TIMEOUT must be positive (got {self.ARXIV_CONNECT_TIMEOUT}), using default 10"
            )
            self.ARXIV_CONNECT_TIMEOUT = 10
        if self.ARXIV_MAX_TOTAL_TIME <= 0:
            logger.warning(
                f"ARXIV_MAX_TOTAL_TIME must be positive (got {self.ARXIV_MAX_TOTAL_TIME}), using default 50"
            )
            self.ARXIV_MAX_TOTAL_TIME = 50
        if self.ARXIV_MAX_BACKOFF <= 0:
            logger.warning(
                f"ARXIV_MAX_BACKOFF must be positive (got {self.ARXIV_MAX_BACKOFF}), using default 30"
            )
            self.ARXIV_MAX_BACKOFF = 30.0

    # 供请求代码取超时：先检查进程环境中是否显式设置新变量名，再兼容旧 REQUEST_TIMEOUT。
    # 这里对变量名做大小写归一，不读 .env，也不是比较两个超时属性谁更大。
    def get_request_timeout(self) -> int:
        """Get request timeout with fallback to legacy REQUEST_TIMEOUT.

        Returns ARXIV_REQUEST_TIMEOUT if explicitly set (case-insensitive),
        otherwise falls back to REQUEST_TIMEOUT (case-insensitive) for
        backward compatibility. Non-positive values clamp to default 30.
        """
        # Check if ARXIV_REQUEST_TIMEOUT was explicitly set (case-insensitive)
        import os

        env_keys = {k.upper(): k for k in os.environ.keys()}

        if "ARXIV_REQUEST_TIMEOUT" in env_keys:
            return self.ARXIV_REQUEST_TIMEOUT
        # Fall back to REQUEST_TIMEOUT if it was explicitly set (case-insensitive)
        if "REQUEST_TIMEOUT" in env_keys:
            # Validate legacy value the same way as ARXIV_REQUEST_TIMEOUT
            if self.REQUEST_TIMEOUT <= 0:
                logger.warning(
                    f"REQUEST_TIMEOUT must be positive (got {self.REQUEST_TIMEOUT}), using default 30"
                )
                return 30
            return self.REQUEST_TIMEOUT
        # Use ARXIV_REQUEST_TIMEOUT default
        return self.ARXIV_REQUEST_TIMEOUT

    # property 让调用者用 settings.STORAGE_PATH 取值，但取值会执行函数并 mkdir 创建目录。
    # 优先取 --storage-path，否则用用户主目录下 .arxiv-mcp-server/papers。
    # Windows 用户主目录可能在 C 盘，后续本项目启动需显式指定 E 盘存储路径。
    @property
    def STORAGE_PATH(self) -> Path:
        """Get the resolved storage path and ensure it exists.

        Returns:
            Path: The absolute storage path.
        """
        path = (
            self._get_storage_path_from_args()
            or Path.home() / ".arxiv-mcp-server" / "papers"
        )
        # resolve() 转为绝对路径，消解 .. 和可解析的链接；不会检查是否属于允许目录。
        # 它不等于完整目录访问限制，不会自动阻止任意路径访问或目录穿越。
        # 未来笔记工具还需服务端编号映射、真实路径与目录归属检查，这些尚未在此实现。
        path = path.resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    # 供 STORAGE_PATH 调用：在 sys.argv 找 --storage-path 后面的值，返回 Path 或 None。
    # 不是完整命令行解析器，没有目录白名单；缺参数或部分解析失败时回退 None。
    def _get_storage_path_from_args(self) -> Path | None:
        """Extract storage path from command line arguments.

        Returns:
            Path | None: The storage path if specified in arguments, None otherwise.
        """
        args = sys.argv[1:]

        # If not enough arguments
        if len(args) < 2:
            return None

        # Look for the --storage-path option
        try:
            storage_path_index = args.index("--storage-path")
        except ValueError:
            return None

        # Early return if --storage-path is the last argument
        if storage_path_index + 1 >= len(args):
            return None

        # Try to resolve the path
        try:
            path = Path(args[storage_path_index + 1])
            return path.resolve()
        except (TypeError, ValueError) as e:
            # TypeError: If the path argument is not string-like
            # ValueError: If the path string is malformed
            logger.warning(f"Invalid storage path format: {e}")
        except OSError as e:
            # OSError: If the path contains invalid characters or is too long
            logger.warning(f"Invalid storage path: {e}")

        return None
