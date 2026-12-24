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

保持后端运行，在另一个终端进入同级的 `simterm` 目录，执行以下命令即可在本次运行中连接后端。

```sh
VITE_USE_MOCK=false VITE_API_BASE_URL=http://127.0.0.1:8000/api pnpm dev
```

要保存到本机配置，可以在前端的 `.env.local` 中写入以下两行并重启 Vite。

```dotenv
VITE_USE_MOCK=false
VITE_API_BASE_URL=http://127.0.0.1:8000/api
```

默认允许来自 `http://localhost:5173` 和 `http://127.0.0.1:5173` 的浏览器请求。前端使用其他地址时，可在启动后端前设置 `SIMTERM_CORS_ORIGINS`，多个来源以逗号分隔。

## 接口

| 方法 | 路径 | 请求体 | 成功响应示例 |
| --- | --- | --- | --- |
| GET | `/api/health` | 无 | `{"status":"ok"}` |
| POST | `/api/login` | 包含 `username` 和 `password` 的 JSON 对象 | `{"id":"alice","roles":["user"]}` |
| POST | `/api/login/guest` | `{}` | `{"id":"guest","roles":["guest"]}` |

账号或密码错误返回 401，缺少必填字段返回 422。登录只返回当前终端需要的用户身份和角色，尚未实现服务端会话或令牌鉴权。

## 测试

```sh
uv run pytest -q
```

测试使用独立的临时 SQLite 文件。
