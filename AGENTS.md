# SimTerm 后端开发约定

本文适用于 `simterm_backend/`。在仓库根目录使用 uv 运行 Python 命令。前端 `../simterm/` 是独立的 Git 仓库，涉及接口变更时对照其 `src/api/`、`src/lib/auth/types.ts` 和 `src/lib/files/types.ts`。

## 开发入口

| 位置 | 职责 |
| --- | --- |
| `pyproject.toml`、`uv.lock`、`.python-version` | Python 版本、依赖、构建和 `dev` 命令 |
| `app/__init__.py`、`app/dev.py` | 项目根目录和 `.env` 加载、开发服务器入口 |
| `app/main.py` | FastAPI 路由、请求响应模型、生命周期、Origin 校验和 Cookie |
| `app/database.py` | SQLite 连接、外键开关和事务提交或回滚 |
| `app/users.py`、`app/create_user.py` | 账号表、密码验证、角色和交互式建号命令 |
| `app/sessions.py` | 会话创建、查询、到期和撤销 |
| `app/files.py` | 文件元数据、磁盘存储、所有者检查和删除审计 |

首次运行 `uv sync --locked`，日常启动用 `uv run dev`。用 `uv add` 或 `uv remove` 管理依赖，保持 `pyproject.toml` 与 `uv.lock` 一致。开发环境以 Python 3.11 为基准。

## 接口与身份

- API 使用 `/api` 前缀。新增写接口复用 `check_origin`。需要身份时依赖 `current_user`，上传和删除复用 `file_manager`，权限与所有权均在后端校验。
- 身份由服务端会话和 `users.role` 推导，响应保持 `{id, roles}` 结构。不要采信客户端提交的角色、上传者或删除人。Guest 没有持久会话，允许匿名列出未删除文件的公开元数据。
- 保留 HttpOnly Cookie 及 `/api` 路径。设置和删除 Cookie 的名称、路径应一致。会话表只存标识摘要。不要把密码、原始会话令牌或带凭据的请求体写入日志及错误响应。
- `app/users.py` 显式定义 Argon2id 参数。修改哈希配置或升级相关依赖时运行 `tests/test_passwords.py`，检查参数和既有账号兼容性。
- 修改请求字段、状态码或响应格式时核对 `/docs` 和前端调用。手工解析的上传表单还需同步 `UploadBatch` 和 OpenAPI 声明。

## 数据与文件

- 通过 `connection()` 使用参数化 SQL。保持各模块的 `initialize()` 可重复执行，变更表结构时兼顾已有 SQLite 文件。时间戳使用 Unix 秒。
- 解析上传表单前先鉴权并检查请求大小。保留文件数和总大小两层限制。用服务端生成的独立存储键写磁盘，原文件名只作元数据，列表响应排除存储键和路径。
- 保持同批上传失败时的文件清理与数据库回滚。阻塞式文件复制在工作线程执行，避免在复制期间持有 SQLite 写锁。
- 删除以文件 ID 为准。`uploader` 只能删除本人上传的文件，`admin` 可删除全部。删除成功后保留原记录和 `deleted_by`、`deleted_at`。磁盘删除失败应回滚数据库变更。
- 配置项调整时同步 [.env.example](.env.example) 和 [README.md](README.md)。本地 `.env`、`.venv/`、SQLite 数据和上传文件留在工作环境中。

## 验证

```sh
uv run --locked pytest -q
uv run --locked pytest -q tests/test_files.py
```

第一条运行全套测试，第二条适用于单独调试文件管理。登录和会话相关测试位于 `tests/test_api.py`、`tests/test_sessions.py`。

使用 `tmp_path` 和 `monkeypatch.setenv` 将 `SIMTERM_DB_PATH`、`SIMTERM_UPLOAD_DIR` 指向临时位置，在进入 `with TestClient(app)` 前完成配置。需要测试启动时读取的上传限制时也在此处设置。不要用开发数据库或真实上传目录执行删除测试。

涉及文件或权限的改动，覆盖访客及普通用户只读、上传者归属、管理员跨用户删除和失败后的磁盘与数据库状态。涉及会话的改动，验证登录、恢复、过期、撤销和访客切换。
