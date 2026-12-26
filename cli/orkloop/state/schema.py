"""The tables of ork.db."""
import os
import sqlite3

from . import core


def columns(c, table):
    return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}


def db():
    os.makedirs(core.STATE, exist_ok=True)
    c = sqlite3.connect(os.path.join(core.STATE, "ork.db"), timeout=60)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript("""
    CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, title TEXT, state TEXT, repo TEXT, base TEXT,
      landing TEXT, suite TEXT, done_cmd TEXT, done_cond TEXT, goal TEXT, cause TEXT, change TEXT,
      created TEXT, closed TEXT, setup TEXT);
    CREATE TABLE IF NOT EXISTS decisions(job TEXT, n INTEGER, text TEXT, by TEXT, date TEXT,
      PRIMARY KEY(job, n));
    CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, job TEXT, kind TEXT, text TEXT, source TEXT,
      state TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, mode TEXT, started TEXT, until TEXT,
      end_action TEXT, when_dry TEXT, authorized TEXT, ended TEXT, brief TEXT);
    CREATE TABLE IF NOT EXISTS run_notes(run INTEGER, kind TEXT, text TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value TEXT, updated TEXT);
    CREATE TABLE IF NOT EXISTS tasks(job TEXT, n INTEGER, title TEXT, role TEXT, model TEXT,
      after TEXT, accept TEXT, brief TEXT, state TEXT, uses TEXT, brief_text TEXT, PRIMARY KEY(job, n));
    CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY, job TEXT, n INTEGER, a INTEGER,
      role TEXT, thread TEXT, wt TEXT, branch TEXT, base_sha TEXT, head TEXT, pr INTEGER,
      parent_tree TEXT, state TEXT, note TEXT, created TEXT, updated TEXT);
    CREATE TABLE IF NOT EXISTS reviews(attempt TEXT, round INTEGER, verdict TEXT, blockers INTEGER,
      followups INTEGER, dismissed INTEGER, thread TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS events(ts TEXT, job TEXT, ref TEXT, kind TEXT, detail TEXT);
    CREATE TABLE IF NOT EXISTS programs(id TEXT PRIMARY KEY, title TEXT, created TEXT);
    CREATE TABLE IF NOT EXISTS dispatches(id INTEGER PRIMARY KEY, attempt TEXT, role TEXT, round INTEGER,
      head TEXT, hash TEXT, path TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS checks(job TEXT, n INTEGER, kind TEXT, key TEXT, ok INTEGER, detail TEXT,
      ts TEXT);
    CREATE TABLE IF NOT EXISTS loops(id INTEGER PRIMARY KEY, job TEXT, n INTEGER, attempt TEXT, phase TEXT,
      state TEXT, seq INTEGER, blocked_rounds INTEGER, total_rounds INTEGER, usd REAL, tokens INTEGER,
      depth INTEGER, config TEXT, red_head TEXT, verified_head TEXT, open_blockers TEXT,
      judged_at_max INTEGER DEFAULT 0, created TEXT, updated TEXT, park_reason TEXT, wait_since TEXT,
      wait_kind TEXT, backoff_s INTEGER, merge_probe TEXT);
    CREATE TABLE IF NOT EXISTS loop_units(id INTEGER PRIMARY KEY, loop INTEGER, seq INTEGER, kind TEXT,
      role TEXT, phase TEXT, model TEXT, session TEXT, unit TEXT, dir TEXT, token TEXT, started TEXT,
      ended TEXT, outcome TEXT, usd REAL, tokens INTEGER, peak_bytes INTEGER, compacted INTEGER DEFAULT 0,
      retry_of INTEGER, error TEXT);
    CREATE TABLE IF NOT EXISTS loop_allowed(loop INTEGER, path TEXT, PRIMARY KEY(loop, path));
    CREATE TABLE IF NOT EXISTS loop_changes(id INTEGER PRIMARY KEY, loop INTEGER, path TEXT, line INTEGER,
      before TEXT, after TEXT, seen BLOB);
    CREATE TABLE IF NOT EXISTS loop_commits(loop INTEGER, unit INTEGER, sha TEXT PRIMARY KEY, role TEXT);
    CREATE TABLE IF NOT EXISTS dossier(id INTEGER PRIMARY KEY, loop INTEGER, section TEXT, author TEXT,
      text TEXT, replaces INTEGER, unit INTEGER, external INTEGER DEFAULT 0, ts TEXT);
    CREATE TABLE IF NOT EXISTS claims(id INTEGER PRIMARY KEY, loop INTEGER, kind TEXT, target TEXT,
      title TEXT, body TEXT, evidence TEXT, state TEXT, verdict TEXT, ref TEXT, task_n INTEGER, ts TEXT);
    CREATE TABLE IF NOT EXISTS memory_entries(id INTEGER PRIMARY KEY, project TEXT, file TEXT, loop INTEGER,
      text TEXT, state TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS hidden(loop INTEGER, path TEXT, sha TEXT, test_ids TEXT,
      PRIMARY KEY(loop, path));
    CREATE TABLE IF NOT EXISTS baseline(loop INTEGER PRIMARY KEY, base TEXT, test_ids TEXT, failing TEXT,
      count INTEGER);
    CREATE TABLE IF NOT EXISTS loop_queue(job TEXT, n INTEGER, prio INTEGER, ts TEXT, PRIMARY KEY(job, n));
    CREATE TABLE IF NOT EXISTS renders(path TEXT PRIMARY KEY, hash TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY, kind TEXT, loop INTEGER, payload TEXT,
      state TEXT, attempts INTEGER DEFAULT 0, next_at TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS spend(day TEXT PRIMARY KEY, usd REAL, tokens INTEGER);
    CREATE TABLE IF NOT EXISTS specs(id TEXT PRIMARY KEY, repo TEXT NOT NULL, title TEXT NOT NULL, doc TEXT,
      created TEXT);
    CREATE TABLE IF NOT EXISTS promises(id TEXT PRIMARY KEY, spec TEXT NOT NULL REFERENCES specs(id),
      n INTEGER NOT NULL, text TEXT NOT NULL, why TEXT,
      state TEXT NOT NULL CHECK(state IN ('new','active','accepted','dropped')), state_why TEXT,
      ask TEXT CHECK(ask IN ('add','drop','accept')), ask_why TEXT, replaces TEXT);
    CREATE TABLE IF NOT EXISTS task_promises(job TEXT NOT NULL, n INTEGER NOT NULL,
      promise TEXT NOT NULL REFERENCES promises(id), proof TEXT NOT NULL, PRIMARY KEY(job, n, promise));
    CREATE TABLE IF NOT EXISTS issue_runs(job TEXT NOT NULL, n INTEGER NOT NULL, repo TEXT NOT NULL,
      number INTEGER NOT NULL, text TEXT NOT NULL, hash TEXT NOT NULL, created TEXT, PRIMARY KEY(job, n));
    CREATE TABLE IF NOT EXISTS issue_new(repo TEXT NOT NULL, hash TEXT NOT NULL, number INTEGER NOT NULL,
      url TEXT NOT NULL, opened INTEGER NOT NULL, PRIMARY KEY(repo, hash));
    """)
    for table, col in (("jobs", "program"), ("jobs", "after_jobs"), ("reviews", "head"),
                       ("attempts", "collapsed"), ("jobs", "loop_config"), ("tasks", "loop_config"),
                       ("loop_units", "runner_build"), ("loops", "heavy_since"), ("loops", "short"),
                       ("loop_units", "ending"), ("loops", "held_all"), ("loops", "failing"),
                       ("loops", "findings")):
        if col not in columns(c, table):
            try:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT")
            except sqlite3.OperationalError:
                if col not in columns(c, table):
                    raise
    return c
