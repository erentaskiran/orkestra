#!/usr/bin/env python3
"""Tests for repo/old_sqlite: no SQL of ork uses a word that SQLite older than 3.35 does not know.
Run: python3 -I tests/repo/test_old_sqlite.py -v"""
import ast
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness

SOURCES = os.path.join(os.path.dirname(harness.HERE), "scripts", "orkloop")
STATEMENT = re.compile(
    r"(?:\A|;)[\s(]*(?:SELECT\b"
    r"|WITH\s+(?:RECURSIVE\s+)?\w+\s*(?:\([^)]*\)\s*)?AS\b"
    r"|(?:INSERT(?:\s+OR\s+\w+)?|REPLACE)\s+INTO\b"
    r"|UPDATE(?:\s+OR\s+\w+)?\s+[\w.?]+\s+SET\b"
    r"|DELETE\s+FROM\b"
    r"|CREATE\s+(?:(?:TEMP|TEMPORARY|UNIQUE|VIRTUAL)\s+)?(?:TABLE|INDEX|VIEW|TRIGGER)\b"
    r"|ALTER\s+TABLE\b"
    r"|DROP\s+(?:TABLE|INDEX|VIEW|TRIGGER)\b)", re.I)
TOO_NEW = re.compile(
    r"\bMATERIALIZED\b|\bRETURNING\b|\bDROP\s+COLUMN\b|\bunixepoch\b|->>?|\b(?:RIGHT|FULL)\s+(?:OUTER\s+)?JOIN\b"
    r"|(?:\)|\bWITHOUT\s+ROWID\s*,)\s*STRICT\b", re.I)
QUOTED = re.compile(r"'(?:[^']|'')*'")


def strings(node):
    if isinstance(node, ast.JoinedStr):
        yield "".join(part.value if isinstance(part, ast.Constant) else "?" for part in node.values)
        for part in node.values:
            if isinstance(part, ast.FormattedValue):
                yield from strings(part.value)
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):
        for child in ast.iter_child_nodes(node):
            yield from strings(child)


def too_new(source):
    found = []
    for text in strings(ast.parse(source)):
        sql = QUOTED.sub("''", text)
        if STATEMENT.search(sql):
            found += [" ".join(word.lstrip("),").split()) for word in TOO_NEW.findall(sql)]
    return found


class OldSqlite(unittest.TestCase):
    def test_no_sql_of_ork_needs_a_newer_sqlite(self):
        found = []
        for folder, _, names in os.walk(SOURCES):
            for name in sorted(names):
                if name.endswith(".py"):
                    path = os.path.join(folder, name)
                    with open(path, encoding="utf-8") as f:
                        found += [f"{os.path.relpath(path, SOURCES)}: {word}" for word in too_new(f.read())]
        self.assertFalse(found, "SQLite older than 3.35 does not know these words; write the SQL without them:\n"
                         + "\n".join(found))

    def test_what_the_scan_finds_and_leaves_alone(self):
        finds = {
            "MATERIALIZED": 'q = "WITH e AS MATERIALIZED (SELECT 1) SELECT * FROM e"',
            "RETURNING": 'q = f"INSERT INTO {table} (a) VALUES (?) RETURNING id"',
            "DROP COLUMN": 'q = "ALTER TABLE t DROP COLUMN a"',
            "STRICT": 'q = "CREATE TABLE t (a INTEGER) STRICT"',
            "unixepoch": 'q = "SELECT unixepoch()"',
            "->": """q = "SELECT a -> '$.b' FROM t" """,
            "->>": """q = "UPDATE t SET a = b ->> '$.c'" """,
            "RIGHT JOIN": 'q = "SELECT * FROM a RIGHT JOIN b USING (id)"',
            "FULL JOIN": 'q = "SELECT * FROM a FULL JOIN b USING (id)"',
            "RIGHT OUTER JOIN": 'q = "SELECT * FROM a RIGHT OUTER JOIN b USING (id)"',
            "FULL OUTER JOIN": 'q = "DELETE FROM t WHERE a IN (SELECT a FROM b FULL OUTER JOIN c USING (a))"',
        }
        for word, source in finds.items():
            for text, expected in ((source, word), (source.replace(word, word.swapcase()), word.swapcase())):
                with self.subTest(text):
                    self.assertEqual(too_new(text), [expected])
        for source in ('def f():\n    """Select the row, returning its value."""',
                       'm = f"{old} -> {new}"',
                       'a = ["--strict-mcp-config"]',
                       'def f() -> int:\n    return 1',
                       'm = "returning its value"',
                       """q = "SELECT * FROM t WHERE a='x -> y'" """):
            with self.subTest(source):
                self.assertEqual(too_new(source), [])


if __name__ == "__main__":
    unittest.main()
