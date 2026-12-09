-- Migration 13: the usage of an OpenCode root session, read from OpenCode's own store. A session of
-- another host, and one whose store did not give a figure, keeps NULL: an unknown cost is never 0.
-- `tokens` and `models` hold JSON text.

ALTER TABLE sessions ADD COLUMN cost_usd REAL;
ALTER TABLE sessions ADD COLUMN tokens TEXT;
ALTER TABLE sessions ADD COLUMN models TEXT;
