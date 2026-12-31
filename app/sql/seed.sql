INSERT INTO roles (name, description) VALUES
    ('admin', 'Manage roles and files'),
    ('uploader', 'Upload files'),
    ('downloader', 'Download unlocked files')
ON CONFLICT(name) DO NOTHING;
