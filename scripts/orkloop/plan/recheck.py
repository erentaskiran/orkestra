"""Whether built promises still hold at the newest base (ork spec recheck, #432).

One `checks` row of kind proof-again per (job, task, proof) says what the last check found; its detail is JSON: sha (the
checked commit), good (the last commit where the proof passed), word (held, broken, unclear), broken (the first commit
found broken), why (for unclear) and merge (the rowid of the newest merged event at the check). spec imports this module
too, so neither uses the other's names while it loads."""
import json
import os
import shlex

from . import spec
from ..attempt import prepare, proofs, tree
from ..guards import proof
from ..state import core, schema


KIND = "proof-again"
SHOWN_MERGES = 5
FETCH_LIMIT_S = 120
KILLED = (137, -9)


def read_row(c, job, n, promise, command):
    """The detail text of the proof-again row of this proof, or None."""
    row = c.execute("SELECT detail FROM checks WHERE job=? AND n=? AND kind=? AND key=?",
                    (job, n, KIND, proof.key(promise, command))).fetchone()
    return row["detail"] if row else None


def newest_merge(c, repo, base, after=0, keys=None):
    """The rowid of the newest merged event of an implement attempt on this repository and base that is newer than
    `after`, else None. keys holds the repo_key of each path for the caller's one pass."""
    keys = {} if keys is None else keys
    for r in c.execute("SELECT e.rowid AS at, j.repo FROM events e JOIN attempts a ON a.id=e.ref JOIN jobs j ON j.id=a.job"
                       " WHERE e.kind='merged' AND e.rowid>? AND a.role='implement' AND j.base=? ORDER BY e.rowid DESC",
                       (after, base)).fetchall():
        if r["repo"] != repo and r["repo"] not in keys:
            keys[r["repo"]] = spec.repo_key(r["repo"])
        if r["repo"] == repo or keys[r["repo"]] == repo:
            return r["at"]
    return None


def built_text(c, p, merge, link):
    """(word, detail) that spec.status gives for a promise whose own task proved it."""
    task, text = f"{link['job']} T{link['n']}", read_row(c, link["job"], link["n"], p["id"], link["proof"])
    row = json.loads(text) if text else {}
    if row.get("word") == "broken":
        return "broken", f"{task}, failed at {row['broken'][:12]}, last passed at {row['good'][:12]}"
    if is_due(c, p, merge, link, row):
        return "built", f"{task} (not checked since the last merge)"
    if row.get("word") == "unclear":
        at = f" at {row['sha'][:12]}" if row["sha"] else ""
        return "built", f"{task} (cannot be checked{at}: {row['why']})"
    return "built", task


def is_due(c, p, merge, link, row, keys=None):
    """Whether a merge that ork knows came after the last check of this proof, or after the promise's own merge."""
    job = core.get_job(c, link["job"])
    repo = c.execute("SELECT repo FROM specs WHERE id=?", (p["spec"],)).fetchone()[0]
    return newest_merge(c, repo, job["base"], row.get("merge") or merge["at"], keys) is not None


def holding(c, p):
    """(merge_of row, task_promises row, text of the proof-again row) of the task that holds promise row p."""
    merge, link = spec.newest_merge(c, c.execute("SELECT job, n, proof FROM task_promises WHERE promise=? AND proof<>?"
                                                 " ORDER BY rowid", (p["id"], spec.PART)).fetchall())
    return merge, link, read_row(c, link["job"], link["n"], p["id"], link["proof"])


def candidates(c, repo=None):
    """What a check needs of every built or broken promise (of one repository), those never checked first, then the one
    checked longest ago: a dict with promise, repo, job, n, command, text (of its row), row, due and merged (its own
    merged event as a dict). Each check writes its row anew, so the rowids of the rows are in the order of the checks."""
    out, keys = [], {}
    checked = {(r["job"], r["n"], r["key"]): r["at"]
               for r in c.execute("SELECT rowid AS at, job, n, key FROM checks WHERE kind=?", (KIND,)).fetchall()}
    for root in [repo] if repo else spec.repos(c):
        for _, promises in spec.promises_in(c, root):
            for p, word, _ in promises:
                if word not in ("built", "broken"):
                    continue
                merge, link, text = holding(c, p)
                row = json.loads(text) if text else {}
                out.append({"promise": p["id"], "repo": root, "job": link["job"], "n": link["n"], "command": link["proof"],
                            "text": text, "row": row, "due": is_due(c, p, merge, link, row, keys),
                            "merged": {k: merge[k] for k in ("at", "head", "detail")}})
    return sorted(out, key=lambda x: (checked.get((x["job"], x["n"], proof.key(x["promise"], x["command"])), 0), x["merged"]["at"]))


def judge(run, sha, good, limit, broken=False):
    """(word, why, flaky) of a proof at the newest base sha. run(commit) gives (answer, seconds, why): passed, red,
    stopped (at the limit of `limit` seconds) or none (it could not run). good is the last commit where it passed, None
    when git has none; broken says that the promise is broken already."""
    first, _, why = run(sha)
    if first == "passed":
        return "held", "", False
    if first == "none":
        return "unclear", why, False
    if broken:
        return "broken", "", False
    if good is None:
        return "unclear", "git has no commit where its proof passed", False
    old, seconds, why = run(good)
    if old != "passed":
        return "unclear", f"its proof does not pass at {good[:12]} either, where it last passed" + (f": {why}" if why else ""), False
    again, _, why = run(sha)
    if again == "passed":
        return "held", "", True
    if again == "none":
        return "unclear", why, False
    if first == again == "stopped" and seconds > limit / 2:
        return "unclear", "its proof runs too close to its time limit", False
    return "broken", "", False


def has(repo, commit):
    return bool(commit) and core.sh(["git", "-C", repo, "rev-parse", "-q", "--verify", f"{commit}^{{commit}}"], check=False)[0] == 0


def last_good(repo, item):
    """The full id of the last commit where the proof passed, or None when git has none of them."""
    named = (item["merged"]["detail"] or "").rpartition(proof.MERGE)
    for commit in (item["row"].get("good"), named[2] if named[1] else None, item["merged"]["head"]):
        if commit and commit != proof.UNKNOWN and has(repo, commit):
            return core.git(repo, "rev-parse", f"{commit}^{{commit}}")
    return None


def newest_base(job):
    """(commit, None) of the newest base, or (None, why) when the repository or its base branch is gone. Failed when a
    fetch fails or takes too long; the caller then writes nothing."""
    repo, base = job["repo"], job["base"]
    if not os.path.isdir(repo or ""):
        return None, f"the folder {repo} is gone"
    if job["landing"] not in ("pr", "gitea"):
        return (core.git(repo, "rev-parse", f"refs/heads/{base}"), None) if has(repo, f"refs/heads/{base}") \
            else (None, f"the branch {base} is gone")
    with core.locked(repo):
        code, out = limited(repo, "fetch", "-q", "origin", base)
        if code == 0:
            return core.git(repo, "rev-parse", tree.base_ref(job)), None
        if limited(repo, "ls-remote", "--exit-code", "--heads", "origin", f"refs/heads/{base}")[0] == 2:
            return None, f"the branch {base} is gone"
    raise core.Failed(f"git fetch failed: {spec.one_line(core.tail(out, 3))}")


def limited(repo, *args):
    """(exit code, output) of a git command that talks to origin, stopped after FETCH_LIMIT_S."""
    try:
        return prepare.sh_limited(shlex.join(["git", "-C", repo, *args]), repo, FETCH_LIMIT_S)
    except core.Failed:
        raise core.Failed(f"git {args[0]} gave no answer in {FETCH_LIMIT_S} s") from None


def range_text(c, repo, base, good, broken):
    """The range of a break as show, the event and the notification give it. Runs git: hold no state lock."""
    text = f"last passed at {good[:12]}, broken at {broken[:12]}"
    if core.sh(["git", "-C", repo, "merge-base", "--is-ancestor", good, broken], check=False)[0]:
        return f"{text}; {good[:12]} is not in the history of {base}, which was rewritten"
    lines = core.git(repo, "log", "--first-parent", "--format=%H %s", f"{good}..{broken}").splitlines()
    if not lines:
        return text
    named = {}
    for r in c.execute("SELECT e.detail, a.job, a.n, t.title FROM events e JOIN attempts a ON a.id=e.ref"
                       " JOIN tasks t ON t.job=a.job AND t.n=a.n WHERE e.kind='merged' AND a.role='implement'").fetchall():
        commit = (r["detail"] or "").rpartition(" ")[2]
        named[commit[:12]] = f"{r['job']} T{r['n']} {r['title']}"
    shown = []
    for line in lines[:SHOWN_MERGES]:
        commit, _, subject = line.partition(" ")
        shown.append(spec.one_line(named.get(commit[:12]) or subject))
    if len(lines) > SHOWN_MERGES:
        shown.append(f"and {len(lines) - SHOWN_MERGES} more")
    return f"{text}, merged between: {'; '.join(shown)}"


def run_by_hand(job, command):
    """run for judge: the proof through proofs.proof_run, as ork verify runs it."""
    def run(sha):
        took = []
        try:
            err, code, out = proofs.proof_run(job, sha, command, limit=proofs.PROOF_LIMIT_S, took=took)
        except core.Stopped:
            return "stopped", took[0], ""
        except (core.Failed, OSError) as e:
            return "none", 0, spec.one_line(str(e))
        if err:
            return "none", 0, spec.one_line(err)
        if code in KILLED:
            return "none", took[0], f"its proof was killed (exit {code})"
        return "passed" if proof.passed(code, out) else "red", took[0], ""
    return run


def check(c, item, job, newest, run, limit, again=True):
    """The result of one check: a dict with row (the new detail), flaky and range. newest is newest_base's answer;
    with again False a broken or unclear promise is not run again on the commit of its row. Writes nothing."""
    row, (sha, why) = item["row"], newest
    broken, flaky = row.get("word") == "broken", False
    good = last_good(job["repo"], item) if sha and not broken else row.get("good")
    if sha is None:
        word = "unclear"
    elif sha == good and not broken:
        word, why = "held", ""
    elif not again and row.get("sha") == sha and row["word"] != "held":
        word, why = row["word"], row["why"]
    else:
        word, why, flaky = judge(run, sha, good, limit, broken)
    first = row.get("broken") if broken else sha
    if broken and word == "unclear":
        word, why = "broken", ""
    new = {"sha": sha or "", "good": sha if word == "held" else good or "", "word": word, "broken": first if word == "broken" else "",
           "why": why, "merge": item["newest"]}
    text = range_text(c, job["repo"], job["base"], new["good"], first) if word == "broken" and not broken else ""
    return {"row": new, "flaky": flaky, "range": text}


def store(c, item, result):
    """Write the result of a check: its one row and the events of a change; the caller holds the state lock and commits.
    The change ("" for none), or None when nothing is written: the row changed meanwhile, or the promise is no longer
    built or broken through this task."""
    job, n, promise, command = item["job"], item["n"], item["promise"], item["command"]
    p = spec.promise_row(c, promise)
    if spec.status(c, p)[0] not in ("built", "broken"):
        return None
    _, link, text = holding(c, p)
    if (link["job"], link["n"], link["proof"], text) != (job, n, command, item["text"]):
        return None
    new, old = result["row"], item["row"].get("word", "held")
    c.execute("DELETE FROM checks WHERE job=? AND n=? AND kind=? AND key=?", (job, n, KIND, proof.key(promise, command)))
    c.execute("INSERT INTO checks VALUES(?,?,?,?,?,?,?)",
              (job, n, KIND, proof.key(promise, command), int(new["word"] != "broken"), json.dumps(new), core.now()))
    if result["flaky"]:
        core.event(c, job, f"T{n}", "promise-flaky", f"{promise} failed once at {new['sha'][:12]}, then passed there")
    if new["word"] == old:
        return ""
    at = f" at {new['sha'][:12]}" if new["sha"] else ""
    kind, detail = {"broken": ("promise-broken", f"{promise} {result['range']}"),
                    "unclear": ("promise-unclear", f"{promise} cannot be checked{at}: {new['why']}"),
                    "held": ("promise-restored", f"{promise} passed{at}")}[new["word"]]
    if kind != "promise-restored" or old == "broken":
        core.event(c, job, f"T{n}", kind, detail)
    return kind


def reminder(c, path):
    """The line that names how many built promises of the repository of path are due, or None."""
    if not path or not c.execute("SELECT 1 FROM specs LIMIT 1").fetchone():
        return None
    repo = spec.repo_key(path)
    n = sum(x["due"] and x["row"].get("word") != "broken" for x in candidates(c, repo))
    return f"{n} built promises are not checked since the last merge: ork spec recheck {repo}" if n else None


def begin(c, item):
    """The item with the newest merged event that its check will cover; read it before the fetch."""
    base = core.get_job(c, item["job"])["base"]
    return dict(item, newest=newest_merge(c, item["repo"], base) or item["merged"]["at"])


def cmd_recheck(a):
    c = schema.db()
    known, wanted = spec.repos(c), None
    if not known:
        print("no specs")
        return
    if a.repo is not None:
        wanted = a.repo if a.repo in known else spec.root_of(a.repo)
        if wanted not in known:
            raise core.Usage(f"no spec for {wanted}; known: {', '.join(known)}")
    found, broken = [x for x in candidates(c, wanted) if x["due"] or x["row"].get("word") in ("broken", "unclear")], 0
    for item in found:
        item, job = begin(c, item), core.get_job(c, item["job"])
        try:
            newest = newest_base(job)
            result = check(c, item, job, newest, run_by_hand(job, item["command"]), proofs.PROOF_LIMIT_S)
        except (core.Failed, OSError) as e:
            broken += item["row"].get("word") == "broken"
            print(f"{item['promise']} was not checked: {spec.one_line(str(e))}", flush=True)
            continue
        with core.locked():
            store(c, item, result)
            c.commit()
        word, detail = spec.status(c, spec.promise_row(c, item["promise"]))
        broken += word == "broken"
        print(f"{item['promise']} {word}: {detail}", flush=True)
    if broken:
        raise core.Failed(f"{broken} broken promise(s)")
    if not found:
        print("nothing to check")
