"""HappyClaw Web 包。

职责：
    * 构建 frontend/ 下的 React 源码，产物输出到 frontend/dist
    * 向 backend 暴露静态资源目录，供 FastAPI 挂载静态文件服务
    * 开发期提供 Vite dev server -> backend 的 API / WebSocket 代理

前端源码本身不是 Python 代码，放在同级的 frontend/ 目录中。
"""

from pathlib import Path

__version__ = "0.1.0"

PACKAGE_ROOT = Path(__file__).resolve().parent
FRONTEND_ROOT = PACKAGE_ROOT.parent / "frontend"
DIST_ROOT = FRONTEND_ROOT / "dist"


def dist_path() -> Path:
    """返回前端构建产物目录（未执行构建时该目录不存在）。"""
    return DIST_ROOT
