-- Migration 15: the undo record of a merge (lib/telemetry/store.py). A merge stores its rows in
-- short transactions, so that hook writers get the write lock between them; each transaction
-- first holds here what it is about to change: the row that is stored now where one is stored,
-- or the key alone where none is. A merge that fails takes its writes back from this table, the
-- last one first, so that it leaves nothing of itself in the record. A merge that ends marks that
-- in merge_done, in one transaction with its watermark, and then drops its rows here. Rows still
-- held without that mark belong to a merge that was interrupted (killed, power loss): the next
-- merge of the record takes them back before it stores anything.
-- Machine-local, never exported.
CREATE TABLE merge_undo (
    step       INTEGER NOT NULL,
    table_name TEXT NOT NULL,
    key        TEXT NOT NULL,
    old_row    TEXT,
    PRIMARY KEY (step, table_name, key)
) WITHOUT ROWID;
CREATE TABLE merge_done (
    id INTEGER PRIMARY KEY CHECK (id = 1)
);
