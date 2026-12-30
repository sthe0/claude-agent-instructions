"""Mutants of the undo journal of a merge (lib/telemetry/store.py, MergeUndo), of the two
passes of a merge that read the same bytes and of the export that refuses a record holding the
rows of a merge that did not end (lib/telemetry/portability.py).

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_STORE_FILE = "scripts/lib/telemetry/store.py"
_PORTABILITY_FILE = "scripts/lib/telemetry/portability.py"
_T = "scripts/tests/test_telemetry_portability.py::"

_FAILS = _T + "test_a_merge_that_fails_stores_all_of_its_export_or_none"
_DIED_BEFORE = _T + "test_what_a_merge_whose_process_died_left_is_taken_back_whole"
_DIED_AFTER = _T + "test_what_a_merge_whose_process_died_after_its_writes_were_kept_left_is_dropped_whole"
_UNFINISHED = _T + "test_an_export_refuses_a_record_whose_merge_did_not_end"


def _store(name, anchor, replacement, *tests):
    return {"name": name, "file": _STORE_FILE, "anchor": anchor, "replacement": replacement,
            "tests": list(tests)}


def _merge(name, anchor, replacement, *tests):
    return {"name": name, "file": _PORTABILITY_FILE, "anchor": anchor, "replacement": replacement,
            "tests": list(tests)}


MUTANTS = [
    # --- the one boundary: the transaction that marks the writes kept -------------------
    _store("undo_takes_back_the_writes_a_merge_marked_kept",
           '        if self.conn.execute("SELECT 1 FROM merge_done").fetchone() is not None:\n',
           "        if False:\n", _FAILS, _DIED_AFTER),
    _store("undo_keeps_the_rows_held_by_a_marked_merge",
           "            _drop_undo(self.conn)\n"
           '            _merge_transaction(self.conn, lambda: self.conn.execute("DELETE FROM merge_done"))\n'
           "            return 0\n",
           '            _merge_transaction(self.conn, lambda: self.conn.execute("DELETE FROM merge_done"))\n'
           "            return 0\n", _FAILS, _DIED_AFTER),
    _store("finish_marks_nothing_kept",
           '            self.conn.execute("INSERT INTO merge_done (id) VALUES (1)")\n',
           "            pass\n", _FAILS, _DIED_AFTER),
    _store("begin_leaves_what_a_merge_that_did_not_end_wrote",
           "        return self.restore()\n",
           "        return 0\n", _DIED_BEFORE, _DIED_AFTER),
    _merge("a_failing_merge_does_not_take_its_writes_back",
            "        except BaseException:\n            undo.restore()\n            raise\n",
            "        except BaseException:\n            raise\n", _FAILS),
    # --- taking back: every held write, the last one first, whole ------------------------
    # The order of the taking back shows where one merge wrote one row in two of its writes.
    _store("undo_takes_the_writes_back_the_first_one_first",
           '            top = self.conn.execute("SELECT MAX(step) FROM merge_undo").fetchone()[0]\n',
           '            top = self.conn.execute("SELECT MIN(step) FROM merge_undo").fetchone()[0]\n',
           _T + "test_a_merge_that_wrote_one_row_in_two_of_its_writes_takes_the_later_write_back_first"),
    _store("undo_deletes_the_row_it_should_put_back",
           '            if old_row is None:\n                conn.execute(f\'DELETE FROM "{table}" WHERE {match}\', '
           "list(names.values()))\n",
           '            if True:\n                conn.execute(f\'DELETE FROM "{table}" WHERE {match}\', '
           "list(names.values()))\n", _FAILS, _DIED_BEFORE),
    _store("undo_puts_the_key_back_where_no_row_was_stored",
           "                conn.execute(f'DELETE FROM \"{table}\" WHERE {match}', list(names.values()))\n",
           "                pass\n", _FAILS, _DIED_BEFORE),
    _store("undo_ignores_a_row_a_write_replaced",
           "        self._hold(table, held, {column[0]: value for column, value in zip(found.description, stored)})\n",
           "        self._hold(table, held, None)\n", _FAILS, _DIED_BEFORE),
    _store("undo_holds_nothing_for_a_row_written_where_none_was_stored",
           "                f'WHERE NOT EXISTS (SELECT 1 FROM \"{table}\" WHERE {match})',\n",
           "                f'WHERE 0 AND NOT EXISTS (SELECT 1 FROM \"{table}\" WHERE {match})',\n",
           _FAILS, _DIED_BEFORE),
    # A failure inside the transaction that holds it (the merges that fail between their
    # transactions never leave one open).
    _store("a_failed_write_is_left_in_its_transaction",
           '        value = work()\n        conn.execute("COMMIT")\n    except BaseException:\n        _rollback(conn)\n        raise\n',
           '        value = work()\n        conn.execute("COMMIT")\n    except BaseException:\n        raise\n',
           _T + "test_a_write_that_fails_inside_its_transaction_leaves_nothing_of_it"),
    # --- dropping what a merge kept, a bounded number of rows per transaction -------------
    _store("undo_drops_every_row_it_kept_in_one_transaction",
           '            "(SELECT step, table_name, key FROM merge_undo LIMIT ?)", (MERGE_CHUNK_ROWS,)).rowcount):\n',
           '            "(SELECT step, table_name, key FROM merge_undo LIMIT -1)", (MERGE_CHUNK_ROWS,)).rowcount):\n',
           _FAILS, _DIED_AFTER),
    # --- an export reads no record that holds the rows of a merge that did not end ----------
    _merge("an_export_takes_the_rows_of_a_merge_that_did_not_end_for_a_delivery",
           "        if store.unfinished_merge(conn):\n",
           "        if False:\n", _UNFINISHED),
    _store("an_export_takes_a_kept_delivery_for_a_merge_that_did_not_end",
           '            and conn.execute("SELECT 1 FROM merge_done").fetchone() is None)\n',
           "            and True)\n", _UNFINISHED),
    _store("an_export_sees_no_rows_held_by_a_merge_that_did_not_end",
           '    return (conn.execute("SELECT 1 FROM merge_undo LIMIT 1").fetchone() is not None\n',
           "    return (False\n", _UNFINISHED),
    # --- the two passes of one merge ------------------------------------------------------
    _merge("the_second_pass_stores_rows_it_did_not_check",
           "        if stored == len(digests) or not hmac.compare_digest(digest, digests[stored]):\n",
           "        if stored == len(digests):\n",
           _T + "test_the_second_pass_refuses_where_it_reads_other_bytes_than_it_checked"),
    _merge("two_merges_of_one_record_run_at_once",
           "    with locks.lease(Path(file).with_name(Path(file).name + MERGE_LOCK_SUFFIX)) as held:\n",
           "    with contextlib.nullcontext(object()) as held:\n",
           _T + "test_a_record_is_merged_by_one_merge_at_a_time"),
]
