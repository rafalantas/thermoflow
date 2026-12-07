-- Operator-entered log of boiler/valve setting changes, used to compare the
-- regime before and after a change. Entries are append-only: a wrong entry is
-- cancelled (cancelled_at) rather than deleted, so the history stays auditable.
-- Changes visible in the telemetry (setpoints, hysteresis) are detected on read
-- and are not stored here.
CREATE TABLE boiler_setting_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    changed_at INTEGER NOT NULL CHECK (changed_at > 0),
    parameter TEXT NOT NULL CHECK (length(parameter) BETWEEN 1 AND 80),
    old_value TEXT CHECK (old_value IS NULL OR length(old_value) <= 40),
    new_value TEXT CHECK (new_value IS NULL OR length(new_value) <= 40),
    note TEXT CHECK (note IS NULL OR length(note) <= 300),
    created_at INTEGER NOT NULL CHECK (created_at > 0),
    cancelled_at INTEGER CHECK (cancelled_at IS NULL OR cancelled_at > 0)
);
CREATE INDEX idx_boiler_setting_changes_time ON boiler_setting_changes(changed_at);
