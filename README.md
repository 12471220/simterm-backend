# SimTerm 后端

FastAPI 为 SimTerm 提供普通登录、访客登录和健康检查。项目使用 uv 管理 Python 3.11、虚拟环境和依赖。

## 本地开发

在 `simterm_backend` 目录执行以下命令。

```sh
uv sync --locked
uv run dev
```

日常启动只需运行 `uv run dev`，默认启用热重载。可以追加 Uvicorn 参数，例如 `uv run dev --port 8001`。

服务默认监听 `http://127.0.0.1:8000`。可打开 [接口文档](http://127.0.0.1:8000/docs) 或 [健康检查](http://127.0.0.1:8000/api/health)。

`uv run` 自动使用项目的 `.venv`。需要手动激活时，在 macOS 或 Linux 上执行 `source .venv/bin/activate`。

## 账号

访客可以直接登录。普通账号需要在后端目录中创建，密码由命令行交互读取。

```sh
uv run python -m app.create_user alice
uv run python -m app.create_user bob --role editor
```

本地数据库默认为项目根目录的 `simterm.sqlite3`，首次启动服务或创建账号时自动创建。每个账号保存用户名、Argon2id 密码哈希和一个 `role` 字段。默认角色为 `user`，可在创建账号时用 `--role` 指定。旧数据库会自动补齐该字段，已有账号的角色默认为 `user`。登录响应保留前端使用的 `roles` 数组，例如 `["editor"]`。

可以通过环境变量 `SIMTERM_DB_PATH` 指定其他数据库文件，服务和建号命令应使用相同路径。

密码哈希参数在 `app/users.py` 中显式指定。Argon2id 使用 64 MiB 内存、3 次迭代、并行度 4，每次生成 16 字节随机盐和 32 字节哈希值。升级依赖时可运行 `uv run pytest` 检查参数和旧账号兼容性。

## 连接前端

保持 `uv run dev` 运行，在同级的 `simterm` 目录执行 `pnpm dev`。使用浏览器打开 Vite 提供的地址。前端默认请求同源的 `/api`，Vite 在开发和预览时将请求转发到 `http://127.0.0.1:8000`。后端修改端口时，在前端的 `.env.local` 设置 `API_PROXY_TARGET` 并重启 Vite。

部署时可让同源反向代理把 `/api` 路径转给 FastAPI。也可以通过前端的 `VITE_API_BASE_URL` 指定完整的同站 API 地址。直接连接时请保持前后端站点一致，例如本机都用 `127.0.0.1`，避免与 `localhost` 混用。

- `SIMTERM_CORS_ORIGINS` 设置后端信任的浏览器来源，多个来源以逗号分隔。默认允许通过 HTTP 访问 `localhost` 或 `127.0.0.1` 的 5173 和 4173 端口。登录和登出也会检查请求的 Origin。替换前端地址或端口时一并更新此配置。
- 生产环境请使用 HTTPS，设置 `SIMTERM_COOKIE_SECURE=true`，并将允许的来源限定为实际前端地址。后端直接收到 HTTPS 请求时也会启用 Secure。
- `VITE_USE_MOCK=true` 使用静态 JSON 演示，不会创建或恢复后端会话。

## 会话和登出

普通登录成功后，浏览器保存有效期为 7 天的 HttpOnly Cookie。后端的 `sessions` 表记录会话标识的 SHA-256 摘要、用户名、创建时间和到期时间。刷新页面时，前端通过 `GET /api/me` 恢复身份并读取最新角色。有效期从登录时起算，访问不会延长它。需要跨重启保留登录时，请将 SQLite 文件保存在持久目录。

在终端输入 `logout` 可以撤销当前会话、清除 Cookie 并返回登录提示。其他设备的会话仍然有效。Guest 只在当前页面内生效，刷新或登出后需要重新登录。

## 接口

| 方法 | 路径 | 请求体 | 成功响应示例 |
| --- | --- | --- | --- |
| GET | `/api/health` | 无 | `{"status":"ok"}` |
| POST | `/api/login` | 包含 `username` 和 `password` 的 JSON 对象 | `{"id":"alice","roles":["user"]}` |
| POST | `/api/login/guest` | `{}` | `{"id":"guest","roles":["guest"]}` |
| GET | `/api/me` | 无 | `{"id":"alice","roles":["user"]}` |
| POST | `/api/logout` | 无 | 204，无响应体 |

账号或密码错误、会话无效或过期返回 401。浏览器来源不被允许时，登录和登出返回 403。缺少必填字段返回 422。

## 测试

```sh
uv run pytest -q
```

测试使用独立的临时 SQLite 文件。
