CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    deleted_at INTEGER,
    last_login_at INTEGER,
    last_login_ip TEXT
);

CREATE TABLE IF NOT EXISTS roles (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE CHECK (trim(name) <> ''),
    description TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS granted (
    username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
    role_id INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    granted_at INTEGER NOT NULL,
    granted_by TEXT REFERENCES users(username) ON DELETE SET NULL,
    PRIMARY KEY (username, role_id)
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id_hash TEXT PRIMARY KEY NOT NULL,
    username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    previous_login_at INTEGER,
    previous_login_ip TEXT
);

CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);

CREATE TABLE IF NOT EXISTS uploaded_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    storage_key TEXT NOT NULL UNIQUE,
    size INTEGER NOT NULL,
    uploaded_by TEXT NOT NULL REFERENCES users(username),
    uploaded_at INTEGER NOT NULL,
    is_lock INTEGER NOT NULL DEFAULT 0 CHECK (is_lock IN (0, 1)),
    deleted_by TEXT REFERENCES users(username),
    deleted_at INTEGER
);
