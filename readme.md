# HappyClaw

三端分离架构：后端主服务（`backend`）、Agent Runner（`agent_runner`）、Web（`web`），
跨端复用的协议与常量放在 `shared`。使用 uv workspace 统一管理，一次 `uv sync` 安装全部包。

## 目录结构

```text
happyclaw_PRE/
├── backend/            # 后端主服务（FastAPI）
│   ├── backend/        # 源码包
│   └── tests/
├── agent_runner/       # Agent Runner（独立进程 / 容器执行体）
│   ├── agent_runner/   # 源码包
│   └── tests/
├── web/                # Web（Python 侧负责前端构建与静态资源服务）
│   ├── web/            # 源码包
│   ├── frontend/       # React 前端源码（构建产物在 frontend/dist）
│   └── tests/
├── shared/             # 三端共享：协议定义、常量、通用工具（无重依赖）
│   ├── shared/
│   └── tests/
├── scripts/            # 环境初始化、开发启动等脚本
├── data/               # 运行时数据（不入库）
│   ├── db/             # SQLite 数据库
│   ├── workspaces/     # 工作区文件（隔离边界）
│   ├── sessions/       # 会话数据
│   ├── ipc/            # 主服务与 Runner 的 IPC 目录
│   ├── keys/           # 加密密钥（不入库）
│   └── logs/
└── pyproject.toml      # uv workspace 根（virtual root，聚合三个端）
```

## 快速开始

```bash
# Windows
powershell -ExecutionPolicy Bypass -File scripts/bootstrap.ps1

# Linux / macOS
bash scripts/bootstrap.sh
```

等价于：

```bash
uv sync                 # 安装 backend / agent_runner / web / shared（editable）
```

验证安装：

```bash
uv run python -c "import backend, agent_runner, web, shared; print('ok')"
```

## 依赖方向

```text
backend       -> shared
agent_runner  -> shared        # Runner 必须保持轻量，禁止反向依赖 backend
web           -> (无内部依赖)
```

`shared` 只放协议与常量，不引入 FastAPI / SQLAlchemy 等重依赖。

## 配置

所有可配置项集中在 `shared/shared/config.py`，从环境变量读取，前缀 `HAPPYCLAW_`，
嵌套字段用双下划线分隔。**分组名必须等于字段名本身**：

```bash
HAPPYCLAW_APP__PORT=9000                  # 对
HAPPYCLAW_DB__PORT=9000                   # 错，字段是 database 不是 db
HAPPYCLAW_SECURITY__SECRET_KEY=xxx        # settings.security.secret_key
HAPPYCLAW_RUNNER__MODE=container          # settings.runner.mode
HAPPYCLAW_APP__CORS_ORIGINS=["http://a"]  # 列表用 JSON 数组
```

完整清单见 `.env.example`，复制为 `.env` 即可生效。用法：

```python
from shared.config import get_settings

settings = get_settings()      # 进程内单例
settings.paths.ensure_dirs()   # 仅启动时调用一次，创建 data/ 下各子目录
```

分组：`app` / `paths` / `database` / `security` / `runner` / `provider` / `queue` /
`channels` / `hardening` / `web` / `logging`。

规则：

- 默认值为本地开发优化，**生产环境缺少 `SECRET_KEY`、`COOKIE_SECURE` 会启动即失败**，不带弱默认值上线
- 派生字段（`database.url`、`security.key_file`）由 `paths.data_root` 计算，改一处即可
- `settings.safe_dict()` 用于打印诊断信息，敏感字段自动脱敏

## 数据库

连接层在 `backend/backend/db/`，异步 SQLAlchemy + SQLite（aiosqlite）。

```python
from backend.db import get_db, get_engine, get_session_factory, init_db

engine = get_engine()                  # 进程内单例，连接串来自 settings.database.url
await init_db(engine)                  # 建表（需先 import 定义模型的模块）
factory = get_session_factory(engine)  # 会话工厂
```

作为 FastAPI 依赖项（步骤 12 起大量使用）：

```python
@router.get("/items")
async def list_items(db: AsyncSession = Depends(get_db)):
    ...
```

`get_db` 会在请求正常结束时自动 commit，抛异常时自动 rollback。

SQLite 的三个坑已在连接层统一处理：

| 默认行为 | 后果 | 这里的处理 |
|---|---|---|
| `foreign_keys=OFF` | 步骤 5-9 建的几十个外键形同虚设 | `PRAGMA foreign_keys=ON` |
| `busy_timeout=0` | 并发写立刻失败而非等待 | `busy_timeout=5000` |
| 回滚日志模式 | 读写互斥 | `journal_mode=WAL` + `synchronous=NORMAL` |

另外：

- 文件库父目录不存在时自动创建；内存库强制 `StaticPool`（否则每个连接都是空库）
- `expire_on_commit=False`（否则 commit 后读属性会触发 async 下的隐式 IO 报错）
- **路径带空格时不百分号编码**。SQLAlchemy 解析 URL 时不解码 database 部分，`%20`
  会被当字面量，SQLite 会去创建名为 `Engineering%20version` 的真实目录，数据落到
  错误位置且不报错。本项目工作区路径恰好含空格，已由测试锁定该行为。

## 测试

```bash
uv run pytest -q
```

`asyncio_mode=auto`，`async def` 测试函数无需额外装饰器。

`scripts/check_db.py` 是一次性诊断脚本，用于确认数据库文件是否真的落在 `data/db`
（`uv run python scripts/check_db.py`）。

## 复现进度

按 `复现.md` 的分层顺序推进，当前完成：

- 第一层：步骤 1（项目骨架）、步骤 3（配置模块）
- 第二层：步骤 4（数据库连接层）、步骤 5（用户相关表）、步骤 6（核心产品模型表）

步骤 2（依赖与工具链）部分完成：已声明 pydantic / pydantic-settings / SQLAlchemy /
aiosqlite / pytest / pytest-asyncio，FastAPI、passlib、cryptography、docker、ruff、mypy
待后续按需补齐（步骤 10 起做认证时补 passlib / itsdangerous）。

已建 8 张表：

| 步骤 | 表 |
|---|---|
| 5 | `users`、`user_sessions`、`invite_codes`、`auth_audit_log` |
| 6 | `agent_profiles`、`workspaces`、`workspace_agent_profiles`、`workspace_runtime_sessions` |

模型约定（步骤 5-9 通用）：

- 枚举列一律用 `base.enum_column()` / `base.enum_check()` 生成，两个坑见 `base.py` 注释
- 删除策略按语义分两类：用户私有资产（Agent、工作区）随用户 `CASCADE` 清除；
  审计与历史记录（审计日志、运行时会话）`SET NULL` 保留

## 工作留痕（必读）

**每次对话结束前，必须把本轮内容追加到 `工作日志.md`**（仓库根目录，只追加不改历史）。

记录要求（详细粒度）：

- 需求（要做什么、为什么）
- 改动（文件 → 改了什么，用表格）
- 设计决定及理由
- 修复的问题与踩过的坑
- 验证结果（测试命令与输出）
- 测试覆盖

规则：

- 只追加，绝不修改或删除已有记录
- 同一天多次对话用序号区分：`## 2026-09-01 #2 — 主题`
- 纯提问、没有产生任何改动也要记一条，写明"仅讨论，无改动"
- 不确定改动意图时标注"（推测）"，不要编造

定时任务 `工作日志自动记录` 每小时兜底一次，捕捉会话间的文件变更。
