-- Correct the identity of an eModul alarm event.
-- The controller's alarm `id` is NOT unique per event: the same id is reused for
-- different alarms and notifications (different type, text and start time).
-- Keying by (module_id, alarm_id) collapsed distinct events into one row, so the
-- table written by migration 004 is not trustworthy. It is only a mirror of the
-- upstream history, so it is rebuilt with the event identity
-- (module_id, alarm_id, started_at) and its collector cursor is reset so the next
-- run back-fills the whole window again.
DROP TABLE emodul_alarms;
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
    PRIMARY KEY (module_id, alarm_id, started_at)
) WITHOUT ROWID;
CREATE INDEX idx_emodul_alarms_started ON emodul_alarms(started_at);
DELETE FROM collector_state WHERE collector_name = 'emodul_alarms';
