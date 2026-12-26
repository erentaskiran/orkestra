"""ork result and ork diff: what one loop changed and what proves it, each as one line of JSON.

Both read ork.db over the read-only connection of ork snapshot, the files of the loop and the objects of its repository,
the last with a git that reads no configuration. FORMAT goes up when a key goes away or changes its meaning."""
import json
import os
import posixpath
import re
import sqlite3
import subprocess
import tempfile

from . import queue, snapshot, store
from ..guards import proof
from ..guards.guards import parse_junit
from ..round import inputs
from ..round.prompt import review_verdict
from ..state import core
from ..step import briefing, mergerecord, verify


FORMAT = 1
DIFF_BOUND = 1024 * 1024
MARGIN = 1024 * 1024
PASSED_VERIFY = "verify-pass"
UNREADABLE = (core.Failed, OSError, ValueError, SyntaxError, subprocess.CalledProcessError)
HEADER = re.compile(rb"^diff --git .*$", re.M)


def args_result(s):
    x = s.add_parser("result", help="what a loop changed and what proves it, as one line of JSON; reads only")
    x.add_argument("loop", help="L<id>")
    x.set_defaults(f=cmd_result)
    x = s.add_parser("diff", help="the diff of a loop as one line of JSON; reads only")
    x.add_argument("loop", help="L<id>")
    x.add_argument("--file", help="only this file, as a path from the top of the repository")
    x.set_defaults(f=cmd_diff)


def cmd_result(a):
    _print(a, _result)


def cmd_diff(a):
    _print(a, _diff)


def _print(a, make):
    lid = queue.loop_id(a.loop)
    path = os.path.abspath(os.path.join(core.STATE, "ork.db"))
    try:
        line = json.dumps(make(a, _read(path, lid)), separators=(",", ":"), allow_nan=False)
    except (core.Usage, core.Failed):
        raise
    except (sqlite3.Error, UnicodeDecodeError) as e:
        raise core.Failed(snapshot.unreadable(path, e)) from None
    except Exception as e:
        raise core.Failed(f"ork {a.cmd} could not read the loop: {type(e).__name__}: {snapshot.one_line(e)}") from None
    print(line)


def _read(path, lid):
    """What ork.db holds about loop lid, read in one transaction."""
    if not os.path.lexists(path):
        raise core.Failed(f"there is no {path}; set ORK_STATE to the state folder of your loops, or make a job first "
                          "with `ork plan-new`")
    snapshot.refuse_emptied(path)
    c = snapshot.connect()
    try:
        c.execute("BEGIN")
        row = None
        if lid < 2 ** 63:
            row = c.execute(
                "SELECT l.id, l.job, l.n, l.state, l.usd, l.updated, t.title, t.accept, i.number AS issue, a.pr,"
                " a.base_sha, a.head, j.repo FROM loops l"
                " LEFT JOIN tasks t ON t.job=l.job AND t.n=l.n"
                " LEFT JOIN issue_runs i ON i.job=l.job AND i.n=l.n"
                " LEFT JOIN attempts a ON a.id=l.attempt"
                " LEFT JOIN jobs j ON j.id=l.job WHERE l.id=?", (lid,)).fetchone()
        if row is None:
            raise core.Usage(f"no loop L{lid}")
        units = c.execute("SELECT seq, kind, role, dir, started, ended, outcome FROM loop_units WHERE loop=?"
                          " ORDER BY seq, id", (lid,)).fetchall()
        commits = [r[0] for r in c.execute("SELECT sha FROM loop_commits WHERE loop=? ORDER BY rowid", (lid,))]
        prof = {k: str(v) for k, v in store.loop_profile(c).items() if v is not None}
        return {"row": row, "units": units, "commits": commits, "hidden": snapshot.secrets(prof),
                "proofs": _proofs(c, row), "briefcheck": briefing.report(c, lid)}
    finally:
        c.close()


def _proofs(c, row):
    """(command, the commits at which it was seen failing, those at which it was last seen passing) of each promise proof."""
    out = []
    for pid, command in proof.proofs(c, row["job"], row["n"]):
        seen = {}
        for kind in ("proof-red", "proof-green"):
            shas = [r[0] for r in c.execute("SELECT DISTINCT detail FROM checks WHERE job=? AND n=? AND kind=? AND key=?",
                                            (row["job"], row["n"], kind, proof.key(pid, command)))]
            seen[kind] = {s for s in shas if proof.seen(c, row["job"], row["n"], kind, pid, command, s)}
        out.append((command, seen["proof-red"], seen["proof-green"]))
    return out


def _count(value):
    return value is None or type(value) is int and value >= 0


def _usable(record, head):
    """Whether record is a whole merge record of head."""
    if not isinstance(record, dict) or not head or record.get("head") != head or not isinstance(record.get("base"), str):
        return False
    files, checks, missing = record.get("files"), record.get("checks"), record.get("diff_missing")
    return (isinstance(files, list) and all(isinstance(f, dict) and isinstance(f.get("path"), str)
                                            and _count(f.get("added")) and _count(f.get("deleted")) for f in files)
            and (checks is None or isinstance(checks, list)) and type(missing) is int and missing >= 0)


def _record(lid, head):
    """(the usable merge record of head or None, the bytes of its merged.diff or None)."""
    folder = os.path.join(core.STATE, "loops", f"L{lid}")
    try:
        with open(os.path.join(folder, "merged.json"), "rb") as f:
            record = json.load(f)
    except (OSError, ValueError, RecursionError):
        return None, None
    if not _usable(record, head):
        return None, None
    try:
        with open(os.path.join(folder, "merged.diff"), "rb") as f:
            return record, f.read()
    except OSError:
        return record, None


def _git(env, *args):
    p = subprocess.run(["git", "--no-replace-objects", *args], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, errors="replace")
    return p.stdout.strip() if p.returncode == 0 else None


def _newest(env, data):
    """The newest commit of the loop's work: the last that ork recorded, or the attempt's head when that one builds on it.
    A head that is the base itself is no work: record_tip writes it for a branch without a commit."""
    row, commits = data["row"], data["commits"]
    head = row["head"] if row["head"] != row["base_sha"] else None
    if not commits:
        return head
    if env and head and head not in commits and _git(env, "merge-base", commits[-1], head) == commits[-1]:
        return head
    return commits[-1]


def _from_git(data, out):
    """Fill head, base and files of out from the repository, as far as it still has them."""
    row = data["row"]
    out["head"] = _newest(None, data)
    if not (row["repo"] and row["base_sha"] and out["head"]):
        return
    try:
        with mergerecord._unconfigured(row["repo"], out["head"]) as env:
            out["head"] = _newest(env, data)
            out["base"] = _git(env, "merge-base", row["base_sha"], out["head"])
            if out["base"]:
                out["files"] = mergerecord._changed_files(env, out["base"], out["head"])
    except UNREADABLE:
        pass


def _change(data):
    """{base, head, files, checks, diff, missing} of the loop, from its merge record or else from git; diff is the stored
    merged.diff, and None when git has to give it."""
    row = data["row"]
    out = dict.fromkeys(("base", "head", "files", "checks", "diff"))
    out["missing"] = 0
    record, diff = _record(row["id"], row["head"])
    if record:
        out.update(base=record["base"], head=record["head"], files=record["files"], checks=record["checks"],
                   diff=diff, missing=record["diff_missing"])
        return out
    _from_git(data, out)
    if not out["head"]:
        out["base"] = row["base_sha"]
    return out


def _result(a, data):
    row, units = data["row"], data["units"]
    change = _change(data)
    issue, title = snapshot.issue_of(row["issue"], row["title"])
    ended = store.since(row["updated"], [u["ended"] for u in units]) if row["state"] in snapshot.ENDED else None
    files = change["files"]
    if files is not None:
        files = [{"path": f["path"].encode("utf-8", "surrogatepass").decode("utf-8", "replace"), "added": f["added"],
                  "deleted": f["deleted"]} for f in files]
    facts = {"base": change["base"], "head": change["head"], "files": files,
             "failed_before": _failed_before(data, change), "tests": _tests(units), "checks": change["checks"]}
    out = {"format": FORMAT, "id": row["id"], "title": title, "issue": issue, "pr": row["pr"], "state": row["state"],
           **facts, "started": store.epoch(units[0]["started"]) if units else None, "ended": ended,
           "usd": snapshot.number(row["usd"]) or 0.0, "claimed": {"reviews": _reviews(units)},
           "not_recorded": [k for k, v in facts.items() if v is None]}
    return snapshot.hide(out, data["hidden"])


def _json(u, name):
    try:
        value = json.loads(store.loop_read(u["dir"], name) or "")
    except (OSError, ValueError, TypeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _passed_verify(units, head):
    """The report of the newest verify step that judged exactly head, when it passed; else None."""
    for u in reversed(units):
        if u["role"] == "verify" and u["outcome"] == "ok":
            report = _json(u, inputs.VERIFY_FILE)
            if head and report.get("head") == head:
                passed = _json(u, "out.json").get("event") == PASSED_VERIFY and not report.get("problems")
                return report if passed else None
    return None


def _red_tests(units):
    """(the rows of the red tests that a passed redcheck saw failing on the base, whether red made claims); the rows are
    None when no redcheck passed for them."""
    red = next((u for u in reversed(units) if u["role"] == "red" and u["outcome"] == "ok"), None)
    if red is None:
        return None, False
    check = next((u for u in reversed(units)
                  if u["role"] == "redcheck" and u["outcome"] == "ok" and u["seq"] > red["seq"]), None)
    if check is None:
        return None, True
    reports = {}
    for name in ("redcheck", "existing"):
        try:
            with open(os.path.join(check["dir"], "junit", name + ".xml")) as f:
                reports[name] = parse_junit(f.read())
        except (OSError, ValueError, SyntaxError):
            reports[name] = {}
    if not any(reports.values()):
        return None, True
    rows = []
    for t in verify._structured(red).get("tests") or ():
        if t["hidden"]:
            rows.append({"kind": "hidden", "name": None})
        elif reports["redcheck"].get(t["id"]) in ("failed", "error") and reports["existing"].get(t["id"]) != "passed":
            rows.append({"kind": "test", "name": t["id"]})
    return rows, True


def _failed_before(data, change):
    head = change["head"]
    report = _passed_verify(data["units"], head)
    if report is None:
        return None
    red, claimed = _red_tests(data["units"])
    if claimed and red is None:
        return None
    rows = list(red or ())
    check, accept = data["briefcheck"], (data["row"]["accept"] or "").strip()
    if check and accept and not report.get("visible") and (check.get("accept") or "").strip() == accept:
        rows.append({"kind": "accept", "name": accept})
    bases = {data["row"]["base_sha"], change["base"]}
    rows += [{"kind": "proof", "name": command} for command, failed, passed in data["proofs"]
             if failed & bases and head in passed]
    return rows if rows or claimed else None


def _suite_step(u):
    """The number k of the step command of unit u that ran the SUITE, None when unit u does not say which did."""
    if u["role"] == "trial":
        return 2
    k = _json(u, verify.SUITE_FILE).get("k")
    return k if type(k) is int else None


def _tests(units):
    """The counts of the newest complete test run of ork whose counts can be read. A red SUITE whose failures cannot be
    counted ends the search, so that no older run stands for it."""
    for u in reversed(units):
        if u["kind"] != "step" or u["role"] not in ("verify", "trial"):
            continue
        visible = _json(u, inputs.VERIFY_FILE).get("visible") if u["role"] == "verify" else None
        if visible:
            outcomes = list(visible.values())
            return {"unit": u["seq"], "passed": outcomes.count("passed"),
                    "failed": outcomes.count("failed") + outcomes.count("error"), "skipped": outcomes.count("skipped")}
        k = _suite_step(u)
        if k is None:
            continue
        folder = os.path.join(u["dir"], f"c{k}")
        rc = (store.loop_read(folder, "rc") or "").strip()
        if not rc:
            continue
        found = None
        if rc not in ("124", "137"):
            found = proof.counts("\n".join(store.loop_read(folder, name) or "" for name in ("out.json", "err.log")))
        if rc != "0" and (found is None or not found[1]):
            return None
        if found:
            return {"unit": u["seq"], "passed": found[0], "failed": found[1], "skipped": found[2]}
    return None


def _reviews(units):
    """What review rounds claim: each that blocked, with its blocking findings that ork did not dismiss."""
    made = []
    for u in units:
        if u["role"] != "review" or u["kind"] != "round" or u["outcome"] != "ok":
            continue
        result = verify._structured(u)
        if not result:
            continue
        findings = inputs.checked(u, result).get("findings") or []
        made.append((u["seq"], review_verdict(result, verify._checks(u)) == "block",
                     [{"id": f.get("id"), "text": f.get("text")} for f in findings if f.get("blocks") is True]))
    return [{"unit": seq, "findings": findings, "passed_later": any(not blocked for _, blocked, _ in made[i + 1:])}
            for i, (seq, blocked, findings) in enumerate(made) if blocked]


def _inside(repo, path):
    """path, or Usage when it leads out of the repository."""
    norm = posixpath.normpath(path)
    if os.path.isabs(path):
        top = os.path.abspath(repo or os.sep)
        if repo and norm.startswith(top + os.sep):
            return path
    elif norm != ".." and not norm.startswith("../"):
        return path
    raise core.Usage(f"{_shown(path)} is outside the repository")


def _shown(path):
    return path.replace("\n", "\\n").replace("\r", "\\r")


def _cut(raw, total, hidden):
    """(the text of raw with its secrets hidden, at most DIFF_BOUND bytes and ending at a line end, the bytes of total that
    it leaves out). Only whole lines of raw are hidden, so no part of a secret stays."""
    whole = raw[:DIFF_BOUND + MARGIN]
    if len(whole) < total:
        whole = whole[:whole.rfind(b"\n") + 1]
    text = snapshot.hide_text(whole.decode("utf-8", "replace"), hidden).encode("utf-8", "replace")
    shown = text
    if len(shown) > DIFF_BOUND:
        shown = shown[:DIFF_BOUND]
        shown = shown[:shown.rfind(b"\n") + 1]
    return shown.decode("utf-8"), total - len(whole) + len(text) - len(shown)


def _parts(raw):
    """The part of each file in a patch, in order. A file whose type changed has two headers that are the same."""
    starts, last = [], None
    for m in HEADER.finditer(raw):
        if m.group() != last:
            starts.append(m.start())
            last = m.group()
    return [raw[a:b] for a, b in zip(starts, [*starts[1:], len(raw)])]


def _stored(change, file, hidden):
    """(diff, missing) from the stored merged.diff."""
    raw, lost = change["diff"], change["missing"]
    if lost:
        raw = raw[:raw.rfind(b"\n") + 1]
        lost += len(change["diff"]) - len(raw)
    if file is None:
        return _cut(raw, len(raw) + lost, hidden)
    parts = _parts(raw)
    at = [f["path"] for f in change["files"]].index(file)
    if at >= len(parts):
        return None, None
    text, missing = _cut(parts[at], len(parts[at]), hidden)
    return text, None if lost and at == len(parts) - 1 else missing


def _made(repo, change, file, hidden):
    """(diff, missing) that git makes now. The files below a folder with the name of file are left out by a pattern, because
    file with a slash at its end also matches a submodule."""
    paths = []
    if file is not None:
        below = re.sub(r"([\\*?\[])", r"\\\1", file) + "/**"
        paths = ["--", f":(literal){file}", f":(exclude,glob){below}"]
    try:
        with mergerecord._unconfigured(repo, change["head"]) as env, tempfile.TemporaryFile() as out:
            cmd = mergerecord._diff_command(change["base"], change["head"], "-p", "--full-index")
            subprocess.run([*cmd, *paths], env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL,
                           check=True)
            total = out.tell()
            out.seek(0)
            return _cut(out.read(DIFF_BOUND + MARGIN), total, hidden)
    except UNREADABLE:
        return None, None


def _diff(a, data):
    row = data["row"]
    file = None if a.file is None else _inside(row["repo"], a.file)
    change = _change(data)
    if file is not None and change["files"] is not None and file not in [f["path"] for f in change["files"]]:
        raise core.Usage(f"no file {_shown(file)} in the diff of L{row['id']}")
    text = missing = None
    if change["diff"] is not None:
        text, missing = _stored(change, file, data["hidden"])
    elif change["base"] and change["head"]:
        text, missing = _made(row["repo"], change, file, data["hidden"])
    out = snapshot.hide({"format": FORMAT, "id": row["id"], "base": change["base"], "head": change["head"],
                         "file": file}, data["hidden"])
    out.update(diff=text, missing=missing)
    out["not_recorded"] = [k for k in ("base", "head", "diff") if out[k] is None]
    return out
