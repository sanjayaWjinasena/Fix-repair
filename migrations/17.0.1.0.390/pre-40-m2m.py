"""Rename the many2many relation tables (and their columns) that still carry Studio names.

The rename of fields / models (pre-10 / pre-20) kept the many2many tables as they were,
because the code names them explicitly (relation=, column1=, column2=). This step gives
them plain names: table <model_table>_<field>_rel, and a column that carried a Studio name
becomes <table>_id. Map: MAP_FILE next to this file (old_table, new_table, old_column1,
new_column1, old_column2, new_column2, model, field).

The same script ships in every module that declares one of these fields; whichever module
upgrades first does the work, the others find the marker and return. Rows are only
renamed, never dropped and recreated, so the links keep their data.
Per row: the table, its columns, the names of its indexes and constraints (Odoo looks
indexes up by name), ir_model_relation.name and ir_model_fields relation_table / column1 /
column2. A row whose old table is gone is skipped (already done or never created); a row
whose new table already exists stops the upgrade (resolve it by hand).
"""
import csv
import hashlib
import logging
import os
import re

from odoo.tools import SQL

_logger = logging.getLogger(__name__)

MAP_FILE = "rename_m2m_all.csv"
MARKER = "studio_rename.m2m_tables"


class RenameConflictError(Exception):
    """A new name already exists in the database: resolve it before upgrading."""


def _load_map():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), MAP_FILE)
    with open(path, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    key = repr(sorted(tuple(sorted(r.items())) for r in rows)).encode()
    return rows, hashlib.sha1(key, usedforsecurity=False).hexdigest()


def _exists(cr, relname):
    cr.execute("SELECT 1 FROM pg_class WHERE relname = %s", (relname,))
    return bool(cr.fetchone())


def _has_column(cr, table, column):
    cr.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_name = %s AND column_name = %s",
        (table, column),
    )
    return bool(cr.fetchone())


def _new_name(name, old_t, new_t, cols):
    if name.startswith(old_t):
        name = new_t + name[len(old_t):]
    for old_c, new_c in sorted(cols, key=lambda c: len(c[0]), reverse=True):
        if old_c != new_c:
            name = re.sub(r"(?<=_)" + re.escape(old_c) + r"(?=_|$)", new_c, name)
    return name


def _rename_row(cr, r):
    old_t, new_t = r["old_table"], r["new_table"]
    cols = [(r["old_column1"], r["new_column1"]), (r["old_column2"], r["new_column2"])]
    if not _exists(cr, old_t):
        return False
    if old_t != new_t:
        if _exists(cr, new_t):
            raise RenameConflictError(f"Table {new_t} already exists ({old_t}).")
        cr.execute(SQL("ALTER TABLE %s RENAME TO %s", SQL.identifier(old_t), SQL.identifier(new_t)))
    for old_c, new_c in cols:
        if old_c != new_c and _has_column(cr, new_t, old_c):
            if _has_column(cr, new_t, new_c):
                raise RenameConflictError(f"Column {new_t}.{new_c} already exists ({old_c}).")
            cr.execute(SQL("ALTER TABLE %s RENAME COLUMN %s TO %s",
                           SQL.identifier(new_t), SQL.identifier(old_c), SQL.identifier(new_c)))
    # constraints first (renaming a primary key / unique constraint renames its index too)
    cr.execute(
        "SELECT con.conname FROM pg_constraint con JOIN pg_class t ON t.oid = con.conrelid "
        "WHERE t.relname = %s",
        (new_t,),
    )
    for (con,) in cr.fetchall():
        new_con = _new_name(con, old_t, new_t, cols)
        if new_con != con and len(new_con) <= 63:
            cr.execute(SQL("ALTER TABLE %s RENAME CONSTRAINT %s TO %s",
                           SQL.identifier(new_t), SQL.identifier(con), SQL.identifier(new_con)))
    cr.execute(
        "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "JOIN pg_class t ON t.oid = i.indrelid WHERE t.relname = %s",
        (new_t,),
    )
    for (idx,) in cr.fetchall():
        new_idx = _new_name(idx, old_t, new_t, cols)
        if new_idx != idx and len(new_idx) <= 63 and not _exists(cr, new_idx):
            cr.execute(SQL("ALTER INDEX %s RENAME TO %s", SQL.identifier(idx), SQL.identifier(new_idx)))
    cr.execute("UPDATE ir_model_relation SET name = %s WHERE name = %s", (new_t, old_t))
    cr.execute(
        "UPDATE ir_model_fields SET relation_table = %s, column1 = %s, column2 = %s "
        "WHERE model = %s AND name = %s",
        (new_t, r["new_column1"], r["new_column2"], r["model"], r["field"]),
    )
    return True


def migrate(cr, version):
    if not version:
        return
    rows, digest = _load_map()
    cr.execute("SELECT value FROM ir_config_parameter WHERE key = %s", (MARKER,))
    done = cr.fetchone()
    if done and done[0] == digest:
        return
    renamed = sum(1 for r in rows if _rename_row(cr, r))
    _logger.info("studio rename: %s of %s many2many tables renamed", renamed, len(rows))
    cr.execute("DELETE FROM ir_config_parameter WHERE key = %s", (MARKER,))
    cr.execute(
        "INSERT INTO ir_config_parameter (key, value, create_date, write_date) "
        "VALUES (%s, %s, now() at time zone 'UTC', now() at time zone 'UTC')",
        (MARKER, digest),
    )
