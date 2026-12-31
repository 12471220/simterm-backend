# SimTerm 后端

[English Version](README.en.md)

SimTerm 后端使用 FastAPI 和 SQLite，提供账号登录、会话恢复、访客访问及文件管理。Python 环境和依赖由 uv 管理。文件内容保存在磁盘，数据库保存文件目录和删除记录。

## 快速启动

安装 uv 后，在 `simterm_backend/` 根目录执行以下命令。项目的 [.python-version](.python-version) 指定 Python 3.11。

```sh
uv sync --locked
uv run dev
```

`uv run dev` 使用项目的 `.venv` 启动 Uvicorn，默认启用热重载。日常启动只需运行第二条命令。需要手动激活环境时，在 macOS 或 Linux 上运行 `source .venv/bin/activate`。

- 访问 [健康检查](http://127.0.0.1:8000/api/health)，正常响应为 `{"status":"ok"}`。
- 打开 [FastAPI 接口文档](http://127.0.0.1:8000/docs) 查看请求和响应结构，也可直接测试多文件上传。
- 保持后端运行，在同级前端目录 `simterm/` 执行 `pnpm install --frozen-lockfile` 和 `pnpm dev`。浏览器打开 Vite 输出的地址。

前端默认通过同源 `/api` 代理访问 `http://127.0.0.1:8000`。如果改用 `uv run dev --port 8001`，在前端 `.env.local` 中设置 `API_PROXY_TARGET=http://127.0.0.1:8001` 后重启 Vite。联调时保持 `VITE_USE_MOCK=false`。

## 账号和权限

访客无需创建账号。要测试上传、下载、锁定或删除，在后端目录按需创建本地账号。命令会交互式读取密码并要求再次确认。

```sh
uv run python -m app.create_user alice
uv run python -m app.create_user bob --role uploader
uv run python -m app.create_user carol --role admin
uv run python -m app.create_user dana --role uploader --role downloader
```

| 身份 | 查看未删除文件 | 上传 | 下载 | 删除 |
| --- | --- | --- | --- | --- |
| 访客、无角色账号及其他角色 | 全部 | 无 | 无 | 无 |
| `uploader` | 全部 | 允许 | 无 | 无 |
| `downloader` | 全部 | 无 | 仅未锁定的文件 | 无 |
| `admin` | 全部 | 允许 | 仅未锁定的文件 | 仅未锁定的文件 |

新账号默认没有角色，登录和恢复会话都返回 `{"id":"alice","roles":[]}`。重复使用 `--role` 可以指定多个角色，重复的角色只保存一次。账号拥有各角色权限的并集。`guest` 是保留的访客身份。

首个管理员通过上面的本地命令创建。所有用户（包括访客）都可在终端运行 `useradd alice`，按提示输入并确认密码。用户名去掉首尾空白后区分大小写，必须唯一。重复创建不会覆盖原账号。注册接口无需登录，创建的新账号没有初始角色，不会自动登录或切换当前会话。

`userlist` 仅限管理员使用，按用户名排序，显示未删除账号的 `ID`、`USERNAME` 和 `ROLES`。管理员可用 `userdel --id 17` 按固定账号 ID 删除账号。`userdel 17` 按用户名匹配。

管理员可用 `userdel alice` 或 `userdel "Alice Chen"` 删除其他账号。服务端在同一事务中清除密码哈希、移除该账号的角色授权并撤销全部会话。原用户名保留，无法重新注册。该账号上传的文件、文件删除记录和对其他账号的授权记录均保留。管理员不能删除自己的账号。

管理员可以在 SimTerm 终端执行 `grant alice downloader` 和 `revoke alice downloader`。目标账号和角色必须已存在。初始化时会补齐 `admin`、`uploader` 和 `downloader` 三个预置角色，本地建号时也可指定自定义角色。服务端每次鉴权都读取当前授权。已登录的用户可执行 `whoami` 刷新终端命令列表。

### 数据库迁移

服务和建号命令共用 `app/database.py` 的初始化入口。空库执行 `app/sql/schema.sql`（版本 1 基线）和 `seed.sql`。未设置版本的旧库先升级到基线，仅在缺少角色表时填充默认角色。重启不会恢复已删除的角色，也不会覆盖自定义描述。

后续变更按顺序添加 `app/sql/migrations/002.sql`、`003.sql` 等脚本，并同步提高 `_SCHEMA_VERSION`。新库和旧库都按 `PRAGMA user_version` 补齐升级。每条 SQL 以分号结尾并独占一行或多行。由 Python 统一管理事务和版本号，脚本中不要自行提交。外键检查或升级失败时整体回滚，版本高于程序支持范围时拒绝启动。

启动服务或运行建号命令时，后端自动把旧的 `users.role` 迁移到 `roles` 和 `granted` 表，再移除旧列。已有的 `user` 和自定义角色会保留。原来没有角色列的账号保持无角色。

初始化时将旧账号的 SQLite 行号迁移为固定的 `users.id`，新账号自动分配递增的 ID。用户名保持唯一，已有会话、角色和文件仍按用户名关联。`users.deleted_at` 对有效账号为空，删除时写入 Unix 秒级时间戳。

`roles` 存储角色名称和说明。`granted` 每行记录一次有效授权，联合主键为 `(username, role_id)`。`granted_at` 记录授权或迁移时的 Unix 秒数，`granted_by` 来自管理员会话，建号和迁移时为空。撤销时只删除对应的授权行。

## 环境配置

默认配置可以直接运行。需要自定义时，将 [.env.example](.env.example) 复制为项目根目录的 `.env`，已有配置可直接编辑。进程环境变量优先，修改后重启服务。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `SIMTERM_DB_PATH` | 项目根目录的 `simterm.sqlite3` | 自定义相对路径从启动进程的工作目录计算。建号命令和服务应指向同一文件 |
| `SIMTERM_UPLOAD_DIR` | `./uploads` | 支持绝对路径，相对路径从后端项目根目录计算 |
| `SIMTERM_UPLOAD_MAX_FILES` | `20` | 每批允许的文件数量上限，正整数 |
| `SIMTERM_UPLOAD_MAX_MIB` | `100` | 每批文件合计大小上限，单位为 MiB，正整数 |
| `SIMTERM_CORS_ORIGINS` | HTTP 下的 `localhost` 和 `127.0.0.1`，端口 `5173` 和 `4173` | 逗号分隔的完整前端来源，包含协议和端口。禁止 `*` |
| `SIMTERM_COOKIE_SECURE` | 未设置 | HTTPS 请求自动启用 Secure。设置为 `true` 可强制启用 |

写请求带有 `Origin` 时，后端会核对来源。若前端换了端口，请将其加入 `SIMTERM_CORS_ORIGINS`。联调时尽量统一使用 `127.0.0.1` 或 `localhost`，避免浏览器将两者视为不同站点。

部署时可通过同源反向代理转发 `/api`，也可在前端构建前设置完整的同站 `VITE_API_BASE_URL`。生产环境使用 HTTPS，将允许来源限定为实际前端地址。若代理终止 TLS 并通过 HTTP 转发给应用，设置 `SIMTERM_COOKIE_SECURE=true`。

## 登录与会话

账号密码由 [app/users.py](app/users.py) 使用显式设置的 Argon2id 参数处理。内存为 64 MiB，迭代 3 次，并行度 4，每次生成 16 字节随机盐和 32 字节哈希值。

普通登录成功时，浏览器通过 `Set-Cookie` 保存 `session_id`，属性包括 `HttpOnly`、`SameSite=Lax` 和 `Path=/api`。`sessions` 表保存会话标识的 SHA-256 摘要、用户名、创建时间和到期时间。有效期从登录起计算 7 天，访问不会延长有效期。

刷新页面时，前端调用 `GET /api/me` 恢复身份。`logout` 撤销当前会话并让浏览器删除 Cookie，其他设备的会话仍然有效。切换到 Guest 会撤销当前浏览器携带的普通会话。Guest 没有持久会话，刷新后需重新登录。

登录和恢复会话时，`X-Current-IP` 响应头提供本次请求的客户端 IP。普通账号的 `X-Last-Login-At`（Unix 秒）和 `X-Last-Login-IP` 提供本次会话开始前最近一次成功登录的时间和 IP。缺少数据时省略对应的响应头。IP 取自 ASGI 的客户端地址，使用反向代理时应配置可信代理，否则可能显示代理地址。

启动时会自动升级旧数据库。每个账号只保留最近一次成功登录的时间和 IP，每个会话另外保存创建时的上次登录信息。刷新、登录失败和访客访问都不会更新账号记录。删除账号时一并清除这些信息。

## 文件与审计

服务启动时自动初始化 `uploaded_files` 表。首次上传时创建文件目录。每份文件使用独立的随机存储键，同名文件可以并存。

启动时会自动给旧版 `uploaded_files` 表补上 `is_lock` 字段。已有文件和新上传的文件默认未锁定（`0`），锁定后为 `1`。接口返回布尔值。只有 `admin` 可以加锁和解锁。锁定后，管理员也无法下载或删除文件，必须先解锁。

- `upload` 支持多选。所有文件使用相同的 `files` 表单字段上传，后端记录原文件名、大小、上传人和 Unix 秒级时间戳。
- `ls` 按 ID 倒序列出未删除文件。**文件元数据允许匿名读取**，包括 ID、文件名、大小、上传人、上传时间和锁定状态。列表不返回磁盘路径、存储键或文件内容。
- `download "notes 1.txt"` 按原文件名下载，重名时用 `download --id 17`。后端按 ID 检查权限和锁定状态，再以附件形式返回文件。
- `filelock "notes 1.txt"` 锁定文件，`filelock --unlock "notes 1.txt"` 解锁。也可以用 `--id 17` 替换文件名。重复执行同一命令不会反转锁定状态。
- `rm "notes 1.txt"` 通过前端精确匹配文件名，遇到重名需用 `rm --id 17`。后端按 ID 校验权限并删除磁盘文件，在原记录写入 `deleted_by` 和 `deleted_at`。

**删除后仅保留审计记录，无法从记录恢复文件内容。** 备份或迁移时应同时保存 SQLite 数据库和上传目录。修改 `SIMTERM_UPLOAD_DIR` 只改变应用读写的位置，已有文件需要随目录迁移。

## HTTP 接口

| 方法 | 路径 | 请求 | 成功响应 |
| --- | --- | --- | --- |
| GET | `/api/health` | 无 | 200，`{"status":"ok"}` |
| POST | `/api/login` | JSON 包含 `username` 和 `password` | 200，身份对象并设置 Cookie |
| POST | `/api/login/guest` | `{}` | 200，`{"id":"guest","roles":["guest"]}` |
| GET | `/api/me` | 会话 Cookie | 200，当前身份对象 |
| POST | `/api/logout` | 当前会话 Cookie | 204，无响应体 |
| POST | `/api/users` | 仅含 `username`、`password` 的 JSON，无需登录 | 201，新账号的身份对象 |
| GET | `/api/users` | 管理员会话 Cookie | 200，所有未删除账号的 `{id, roles}` 数组 |
| GET | `/api/users?details=true` | 管理员会话 Cookie | 200，未删除账号的 `{id, username, roles}` 数组，`id` 为数字 |
| DELETE | `/api/users?username=alice` 或 `/api/users?id=17` | 管理员会话 Cookie，查询参数 `username` 和 `id` 必须且只能指定一项 | 204，无响应体 |
| GET | `/api/roles` | 管理员会话 Cookie | 200，按 ID 排序的 `{id, name, description}` 数组 |
| POST | `/api/roles/grant` | 管理员会话 Cookie 和 `{"username":"alice","role":"uploader"}` | 200，授权后目标账号的身份对象 |
| POST | `/api/roles/revoke` | 管理员会话 Cookie 和 `{"username":"alice","role":"uploader"}` | 200，撤销后目标账号的身份对象 |
| GET | `/api/files` | 无 | 200，文件元数据数组 |
| POST | `/api/files` | 会话 Cookie 和 `multipart/form-data`，每个文件使用 `files` 字段 | 201，本批上传的文件元数据数组 |
| GET | `/api/files/{file_id}/download` | `downloader` 或 `admin` 的会话 Cookie 和文件 ID | 200，原文件名的二进制附件 |
| PUT | `/api/files/{file_id}/lock` | 管理员会话 Cookie 和 JSON，`{"is_lock":true}` 加锁，`{"is_lock":false}` 解锁 | 204，无响应体 |
| DELETE | `/api/files/{file_id}` | 管理员会话 Cookie 和文件 ID | 204，无响应体 |

单个文件的元数据格式如下。

```json
{
  "id": 17,
  "name": "notes 1.txt",
  "size": 3,
  "uploaded_by": "bob",
  "uploaded_at": 1735689600,
  "is_lock": false
}
```

| 状态码 | 常见原因 |
| --- | --- |
| 400 | 文件数超限，或表单中包含普通文本字段 |
| 401 | 账号或密码错误，或受保护的接口缺少有效会话 |
| 403 | 浏览器来源不受信任、角色权限不足、尝试删除自己的账号，或尝试下载或删除已锁定文件 |
| 404 | 目标账号或角色不存在，或文件不存在或已经删除 |
| 409 | 用户名已存在或由已删除账号保留 |
| 411 | 上传请求缺少有效的 `Content-Length` |
| 413 | 上传批次超过大小上限 |
| 415 | 上传请求未使用 `multipart/form-data` |
| 422 | 缺少必填字段、建号参数无效、文件名或文件 ID 无效，或 `is_lock` 不是布尔值 |

## 测试

```sh
uv run --locked pytest -q
```

测试使用临时 SQLite 数据库和上传目录。测试覆盖账号兼容性、会话、权限、上传失败清理和删除审计。项目结构与维护约定见 [AGENTS.md](AGENTS.md)。
