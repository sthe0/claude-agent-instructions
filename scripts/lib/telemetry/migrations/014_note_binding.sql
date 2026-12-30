-- Migration 14: the value binding of a cause note (R9). Two private columns of the record:
-- the opening (a per-row random salt, hex) and the commitment (HMAC-SHA256, under that salt, of
-- the note bound to its field, its row and the origin that recorded it; lib/telemetry/cause.py).
-- Generated once at capture or by the controlled migration
-- (store.migrate_note_bindings), never by the read-only export: a default export carries the
-- commitment and the omission marker in the note's place, never the prose, never the salt.
ALTER TABLE causes ADD COLUMN note_binding_salt TEXT;
ALTER TABLE causes ADD COLUMN note_binding TEXT;