INSERT INTO roles (name)
SELECT DISTINCT role FROM legacy_accounts WHERE trim(role) <> ''
ON CONFLICT(name) DO NOTHING;

INSERT INTO granted (username, role_id, granted_at)
SELECT a.username, r.id, CAST(strftime('%s', 'now') AS INTEGER)
FROM legacy_accounts AS a JOIN roles AS r ON r.name = a.role
WHERE a.role IS NOT NULL
ON CONFLICT(username, role_id) DO NOTHING;
