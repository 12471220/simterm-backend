# SimTerm Backend

[简体中文](README.md)

The SimTerm backend uses FastAPI and SQLite to support account login, session recovery, guest access, and file management. uv manages the Python environment and dependencies. File contents live on disk, while SQLite stores the file catalog and deletion records.

## Quick start

Install uv, then run these commands from the root of `simterm_backend/`. The project’s [.python-version](.python-version) specifies Python 3.11.

```sh
uv sync --locked
uv run dev
```

`uv run dev` starts Uvicorn in the project’s `.venv` with automatic reload enabled by default. For subsequent launches, only the second command is needed. To activate the environment manually on macOS or Linux, run `source .venv/bin/activate`.

- Visit the [health check](http://127.0.0.1:8000/api/health). A healthy server returns `{"status":"ok"}`.
- Open the [FastAPI docs](http://127.0.0.1:8000/docs) to inspect request and response schemas or test multi-file uploads.
- Leave the backend running. In the sibling frontend directory `simterm/`, run `pnpm install --frozen-lockfile` and `pnpm dev`. Open the URL printed by Vite.

By default, the frontend uses a same-origin `/api` proxy to reach `http://127.0.0.1:8000`. If you start the backend with `uv run dev --port 8001`, set `API_PROXY_TARGET=http://127.0.0.1:8001` in the frontend’s `.env.local` and restart Vite. Keep `VITE_USE_MOCK=false` when testing against the backend.

## Accounts and permissions

Guests do not need an account. To test uploads, downloads, locking, or deletion, create local accounts as needed from the backend directory. Each command prompts you to enter and confirm a password.

```sh
uv run python -m app.create_user alice
uv run python -m app.create_user bob --role uploader
uv run python -m app.create_user carol --role admin
uv run python -m app.create_user dana --role uploader --role downloader
```

| Identity | List undeleted files | Upload | Download | Delete |
| --- | --- | --- | --- | --- |
| Guests, accounts without roles, and other roles | All | No | No | No |
| `uploader` | All | Yes | No | No |
| `downloader` | All | No | Unlocked files only | No |
| `admin` | All | Yes | Unlocked files only | Unlocked files only |

New accounts have no roles by default. Login and session recovery both return `{"id":"alice","roles":[]}` for such an account. Repeat `--role` to assign multiple roles. Duplicate entries count once. Accounts get the combined permissions of all their roles. The identity `guest` is reserved for visitors.

Create the first admin locally as shown above. Anyone, including a guest, can run `useradd alice` in the terminal and enter the password twice when prompted. Usernames are unique and case-sensitive after trimming surrounding whitespace. Duplicate requests leave the existing account intact. Registration requires no login and creates an account with no roles. It does not sign in the new account or change the current session.

Only admins can use `userlist`. It shows `ID`, `USERNAME` and `ROLES` for active accounts in username order. `userdel --id 17` targets account ID 17. `userdel 17` targets the username `17`.

Admins can run `userdel alice` or `userdel "Alice Chen"` to delete another account. A single transaction clears its password hash, removes its roles and revokes all its sessions. The username stays reserved. Uploaded files, file deletion records and grants made to other accounts remain intact. Admins cannot delete their own accounts.

Admins can run `grant alice downloader` and `revoke alice downloader` in SimTerm. The account and role must already exist. Initialization adds any missing built-in roles (`admin`, `uploader`, and `downloader`). Local account creation can also define custom roles. The server reads current grants for every protected request. Signed-in users can run `whoami` to refresh the terminal command list.

### Database migration

The server and account CLI share `app/database.py`. New databases load the version 1 baseline from `app/sql/schema.sql` and defaults from `seed.sql`. Unversioned databases are upgraded to the baseline and seeded only if the roles table is missing. Restarts preserve role deletions and custom descriptions.

Add consecutive scripts under `app/sql/migrations/` starting with `002.sql` and increment `_SCHEMA_VERSION`. Both new and existing databases apply pending upgrades according to `PRAGMA user_version`. End each statement with a semicolon on its own or the statement’s last line. Python controls the transaction and version. Failed upgrades or foreign key checks roll back all changes. Newer databases are rejected.

On startup or local account creation, the backend migrates existing `users.role` values into `roles` and `granted` before removing the old column. Existing `user` and custom roles are preserved. Accounts from schemas without a role column keep an empty role list.

Initialization copies existing SQLite row IDs into the permanent `users.id` column. New accounts receive increasing IDs. Usernames stay unique and link existing sessions, grants and files to accounts. `users.deleted_at` remains null for active accounts and records deletion time in Unix seconds.

`roles` stores role names and descriptions. Each row in `granted` represents one active assignment with the composite primary key `(username, role_id)`. The `granted_at` timestamp records the grant or migration time in Unix seconds. The admin session supplies `granted_by`, which is null for local account creation and migration. Revocation removes only the corresponding assignment.

## Environment configuration

The defaults work out of the box. To customize them, copy [.env.example](.env.example) to `.env` in the project root or edit your existing file. Process environment variables take precedence. Restart the server after making changes.

| Variable | Default | Description |
| --- | --- | --- |
| `SIMTERM_DB_PATH` | `simterm.sqlite3` in the project root | Custom relative paths resolve from the process working directory. Use the same file for account creation and the server |
| `SIMTERM_UPLOAD_DIR` | `./uploads` | Accepts absolute paths. Relative paths resolve from the backend project root |
| `SIMTERM_UPLOAD_MAX_FILES` | `20` | Maximum files per batch. Must be a positive integer |
| `SIMTERM_UPLOAD_MAX_MIB` | `100` | Maximum total size per batch in MiB. Must be a positive integer |
| `SIMTERM_CORS_ORIGINS` | `localhost` and `127.0.0.1` over HTTP on ports `5173` and `4173` | Comma-separated frontend origins including scheme and port. Wildcard `*` is forbidden |
| `SIMTERM_COOKIE_SECURE` | Unset | HTTPS requests automatically enable Secure. Set to `true` to always enable it |

The backend checks the `Origin` header on write requests when present. If the frontend changes ports, add the new origin to `SIMTERM_CORS_ORIGINS`. Use either `127.0.0.1` or `localhost` consistently during development so the browser treats both services as part of the same site.

For deployment, forward `/api` through a same-origin reverse proxy or set `VITE_API_BASE_URL` to a full same-site API URL before building the frontend. In production, use HTTPS and restrict allowed origins to the actual frontend addresses. If the proxy terminates TLS and forwards requests to the application over HTTP, set `SIMTERM_COOKIE_SECURE=true`.

## Login and sessions

[app/users.py](app/users.py) hashes passwords with explicit Argon2id settings. Each hash uses 64 MiB of memory, 3 iterations, a parallelism of 4, and a fresh 16-byte random salt to produce a 32-byte hash.

After a successful account login, the browser stores the `session_id` cookie received via `Set-Cookie`. Its attributes include `HttpOnly`, `SameSite=Lax`, and `Path=/api`. The `sessions` table stores a SHA-256 digest of the session ID, the username, and creation and expiration timestamps. Sessions expire 7 days after login. Activity does not extend that period.

On page refresh, the frontend calls `GET /api/me` to restore the current identity. `logout` revokes the current session and instructs the browser to delete the cookie. Sessions on other devices remain valid. Switching to guest access revokes the account session sent by the current browser. Guests have no persistent session and must log in again after refreshing the page.

Login and session recovery return the client IP for the request in the `X-Current-IP` response header. For account sessions, `X-Last-Login-At` (Unix seconds) and `X-Last-Login-IP` describe the most recent successful login before this session began. The server omits unavailable headers. The IP comes from the ASGI client address. Configure trusted proxies when deploying behind a reverse proxy, or the terminal may show the proxy address.

Startup migrates existing databases automatically. Each account keeps the time and IP of its latest successful login. Each session keeps a snapshot of the previous login at session creation. Refreshing, failed logins and guest access leave the account record unchanged. Deleting the account clears this information.

## Files and audit records

At startup, the server initializes the `uploaded_files` table. The first upload creates the storage directory. Each file gets its own random storage key, so multiple files can share a name.

Startup automatically adds the `is_lock` column to older `uploaded_files` tables. Existing files and new uploads start unlocked (`0`). A locked file has the value `1`. The API returns a boolean. Only users with the `admin` role can lock and unlock files. Even admins must unlock a locked file before downloading or deleting it.

- `upload` supports multiple selections. Each file uses the same `files` form field. The backend records the original filename, size, uploader, and Unix timestamp in seconds.
- `ls` lists undeleted files in descending ID order. **Anyone can read file metadata anonymously**, including IDs, filenames, sizes, uploaders, upload times, and lock status. The list excludes disk paths, storage keys, and file contents.
- `download "notes 1.txt"` downloads a file by its original name. Use `download --id 17` for duplicate names. The backend checks permissions and lock status by ID before streaming the file as an attachment.
- `filelock "notes 1.txt"` locks a file and `filelock --unlock "notes 1.txt"` unlocks it. You can replace the name with `--id 17`. Repeating the same command keeps the same lock state.
- For `rm "notes 1.txt"`, the frontend looks for an exact filename match. If several files match, specify an ID with `rm --id 17`. The backend checks permissions by file ID, deletes the file from disk, and writes `deleted_by` and `deleted_at` to the original record.

**Only the audit record remains after deletion. It cannot restore the file contents.** Back up or migrate the SQLite database and upload directory together. Changing `SIMTERM_UPLOAD_DIR` only changes where the application reads and writes files. Move existing files to the new directory as well.

## HTTP API

| Method | Path | Request | Success response |
| --- | --- | --- | --- |
| GET | `/api/health` | None | 200, `{"status":"ok"}` |
| POST | `/api/login` | JSON with `username` and `password` | 200, identity object and a session cookie |
| POST | `/api/login/guest` | `{}` | 200, `{"id":"guest","roles":["guest"]}` |
| GET | `/api/me` | Session cookie | 200, current identity object |
| POST | `/api/logout` | Current session cookie | 204, no body |
| POST | `/api/users` | JSON containing only `username` and `password`. No login required | 201, new account identity |
| GET | `/api/users` | Admin session cookie | 200, array of `{id, roles}` objects for active accounts |
| GET | `/api/users?details=true` | Admin session cookie | 200, active accounts as `{id, username, roles}` with numeric IDs |
| DELETE | `/api/users?username=alice` or `/api/users?id=17` | Admin session cookie and exactly one query parameter, `username` or `id` | 204, no body |
| GET | `/api/roles` | Admin session cookie | 200, array of `{id, name, description}` sorted by ID |
| POST | `/api/roles/grant` | Admin session cookie and `{"username":"alice","role":"uploader"}` | 200, target account identity after the grant |
| POST | `/api/roles/revoke` | Admin session cookie and `{"username":"alice","role":"uploader"}` | 200, target account identity after revocation |
| GET | `/api/files` | None | 200, array of file metadata objects |
| POST | `/api/files` | Session cookie and `multipart/form-data` with a `files` field for each file | 201, array of file metadata objects for this batch |
| GET | `/api/files/{file_id}/download` | Session cookie for `downloader` or `admin` and file ID | 200, binary attachment with the original filename |
| PUT | `/api/files/{file_id}/lock` | Admin session cookie and JSON, `{"is_lock":true}` to lock or `{"is_lock":false}` to unlock | 204, no body |
| DELETE | `/api/files/{file_id}` | Admin session cookie and file ID | 204, no body |

Example metadata for one file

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

| Status | Common causes |
| --- | --- |
| 400 | Too many files or plain text fields in the form |
| 401 | Invalid username or password, or no valid session for a protected endpoint |
| 403 | Untrusted browser origin, insufficient permissions, an attempt to delete your own account, or an attempt to download or delete a locked file |
| 404 | Unknown account or role, or a missing or deleted file |
| 409 | Username is in use or reserved by a deleted account |
| 411 | Upload request lacks a valid `Content-Length` |
| 413 | Upload batch exceeds the size limit |
| 415 | Upload request does not use `multipart/form-data` |
| 422 | Missing required field, invalid account details, invalid filename or file ID, or a non-boolean `is_lock` value |

## Tests

```sh
uv run --locked pytest -q
```

Tests use a temporary SQLite database and upload directory. They cover compatibility with existing accounts, sessions, permissions, cleanup after failed uploads, and deletion audits. See [AGENTS.md](AGENTS.md) for the project structure and maintenance guidelines.
