-- eModul controller alarm history (alarm / warning / notification).
-- An alarm has a lifecycle: it is created when it starts and its clear time is
-- filled in later, so rows are upserted by (module_id, alarm_id).
CREATE TABLE emodul_alarms (
    module_id TEXT NOT NULL,
    alarm_id INTEGER NOT NULL CHECK (alarm_id > 0),
    started_at INTEGER NOT NULL CHECK (started_at > 0),
    cleared_at INTEGER CHECK (cleared_at IS NULL OR cleared_at > 0),
    alarm_type TEXT NOT NULL,
    txt_id INTEGER,
    value TEXT,
    unit TEXT,
    payload_json TEXT NOT NULL,
    first_seen_at INTEGER NOT NULL CHECK (first_seen_at > 0),
    updated_at INTEGER NOT NULL CHECK (updated_at > 0),
    PRIMARY KEY (module_id, alarm_id)
) WITHOUT ROWID;
CREATE INDEX idx_emodul_alarms_started ON emodul_alarms(started_at);
