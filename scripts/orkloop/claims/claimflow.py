"""ork loop: claims from rounds to issues and tasks (design §10, §15; requirements I1-I7, O3).

- record_claims: the claims[] of a collected round (already T11-filtered by mutation.leak_filter) become claims rows,
  capped by loop.claim_budget and loop.claim_depth (I1, I6), each listed in the dossier's Claims section. An
  issue claim gets a forge `fetch` outbox row; a task claim a task row in state proposed at once (I5).
- Every forge call runs in a post step (outbox kind forge), never in the tick and never in a round. `fetch`
  stores the target's visibility, its open issues matching the title and the files the evidence cites as the
  claim's context, and the claim becomes `verifying`. `post` files the issue (label ork-found, created once when
  missing) or comments on the open issue it duplicates (I3, I4).
- The claim-verify round (I2) is a side round: its loop_units row has loop NULL (as a post step's), role
  claim_verify and seq = the claim id, so the loop's own units, steps and phase never see it. It runs with the
  read-only settings of its loop (no network: empty allowedDomains) and gets the CLAIM, EVIDENCE and the fetched
  context in its prompt. The runner counts it against loop.parallel, admission and the day's spend, starts it
  after the started loops' units and before new loops, and none after a budget stop (§15). A round that gives no
  valid verdict is retried once; the second failure rejects the claim.
- confirmed and duplicate claims are held while their loop runs (I4); once it is done, parked or cancelled the
  text is redacted (I7) and, for a private target, posted; a public target waits in confirmed-pending for
  `ork claim approve`, which decides new issue or comment (on the issue the duplicate verdict's ref names) and
  prints that decision with its redacted text; the post step then posts exactly that, without a new search.
- `ork claim list|approve|refuse`; approving a task claim needs a brief with EDIT/CREATE lines and an ACCEPT
  and queues a loop one level deeper than the loop that proposed it."""
import json
import os
import re
import secrets
import shutil
import urllib.parse
import uuid

from . import claims
from ..forge import gitea, pull
from ..loop import admission, listing, post, queue, store, systemd
from ..round import collect, dirs, inputs, launch, settings as settings_mod
from ..state import briefs, core, schema
from ..step import mutation
from ..round.prompt import build_prompt, load_schema, validate_result
from ..state.core import Refused, Usage


def args_claim_list(cs):
    y = cs.add_parser("list", help="every claim with its state"); y.add_argument("--loop", help="L<id>")
    y.set_defaults(f=cmd_claim_list)


def args_claim_approve(cs):
    y = cs.add_parser("approve", help="queue a proposed task claim as a loop (brief with EDIT/CREATE lines and an"
                      " ACCEPT required), or post a confirmed-pending issue claim (prints the redacted text)")
    y.add_argument("id", type=int); y.add_argument("--brief", help="brief file for a task claim")
    y.add_argument("--accept", help="ACCEPT command for a task claim"); y.set_defaults(f=cmd_claim_approve)


def args_claim_refuse(cs):
    y = cs.add_parser("refuse", help="refuse a proposed or confirmed-pending claim (a task claim's task is cancelled)")
    y.add_argument("id", type=int); y.add_argument("--reason"); y.set_defaults(f=cmd_claim_refuse)


ROLE = "claim_verify"
ENDED = ("done", "parked", "cancelled")
TRIES = 2
NOT_ADMITTED = "not admitted: "
FETCH_FAILED = "fetch failed: "
CONTEXT = "context.json"
APPROVED = "approved.json"
SELF_ISSUE = "self-issue.json"
SELF_REASON = "claim-self-recurring"
CITE = re.compile(r"(?<![\w./-])([\w.-][\w./-]*):(\d+)(?:-(\d+))?")
CITE_MAX, CITE_AROUND, CITE_LINES, SEARCH_LIMIT = 10, 3, 40, 50


def claim_dir(cid):
    return os.path.join(os.path.abspath(core.STATE), "claims", f"c{cid}")


def _read_json(cid, name):
    try:
        with open(os.path.join(claim_dir(cid), name)) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def _write_json(cid, name, data):
    path = os.path.join(claim_dir(cid), name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        json.dump(data, f, indent=1)
    os.replace(path + ".tmp", path)


def _claim(c, cid):
    cl = c.execute("SELECT * FROM claims WHERE id=?", (cid,)).fetchone()
    if cl is None:
        raise Usage(f"no claim {cid}")
    return cl


def _loop(c, lid):
    return c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()


def _event(c, cl, kind, detail):
    loop = _loop(c, cl["loop"])
    core.event(c, loop and loop["job"], f"L{cl['loop']}", kind, f"claim {cl['id']}: {detail}")


def needs_approval(cid):
    """I7 from the fetched visibility; without a fetch the target counts as public."""
    return claims.needs_approval((_read_json(cid, CONTEXT) or {}).get("visibility"), None)


def pending_notice(c, lid, text):
    """O3: one notification per loop for its claims that wait for approval."""
    if c.execute("SELECT 1 FROM outbox WHERE kind='notify' AND loop=? AND json_extract(payload, '$.reason')="
                 "'claim-pending'", (lid,)).fetchone():
        return
    post.outbox_add(c, "notify", lid, {"loop": lid, "reason": "claim-pending", "text": text})


def anchors(evidence):
    """{(path, line)} the evidence cites: the first CITE_MAX matches of CITE whose path contains / or . and is
    not all digits, so times and ports (10:00, localhost:8080) are not anchors."""
    out = set()
    for m in list(CITE.finditer(evidence or ""))[:CITE_MAX]:
        path = m.group(1)
        if ("/" in path or "." in path) and not path.isdigit():
            out.add((path, int(m.group(2))))
    return frozenset(out)


def _self_cluster(c, cl):
    """The label of the cluster a new staged claim joins: the ref of the lowest-id other staged-self claim that
    shares an anchor with it or has a similar title, else its own id."""
    mine = anchors(cl["evidence"])
    for o in c.execute("SELECT * FROM claims WHERE state='staged-self' AND id<>? ORDER BY id", (cl["id"],)):
        if (mine & anchors(o["evidence"])) or claims.title_jaccard(cl["title"], o["title"]) >= claims.SELF_JACCARD:
            return o["ref"] or f"self:c{o['id']}"
    return f"self:c{cl['id']}"


def _self_issue(c, members):
    """{title, body} of the issue text for a cluster, each member redacted by its own loop's redactor."""
    reds = {}
    for m in members:
        if m["loop"] not in reds:
            loop = _loop(c, m["loop"])
            reds[m["loop"]] = redactor(c, loop, store.loop_cfg(c, loop))
    first = members[0]
    lines = [f"- L{m['loop']} claim {m['id']}: {reds[m['loop']](m['evidence'])}" for m in members]
    loops = sorted({m["loop"] for m in members})
    tail = (f"Reported by ork loops {', '.join(f'L{x}' for x in loops)} "
            f"(claims {', '.join(str(m['id']) for m in members)}); staged because loop.self_repo is unset.")
    return {"title": reds[first["loop"]](first["title"]),
            "body": reds[first["loop"]](first["body"]) + "\n\nEvidence:\n" + "\n".join(lines) + "\n\n" + tail}


def stage_self(c, cl):
    """Cluster a staged-self claim and, the first time its cluster spans claims.SELF_LOOPS distinct loops, write
    the redacted issue text and one notify row. Runs in the caller's transaction, never commits and never raises
    for a failure to build the text: that is a claim-self-skipped event and the next member retries."""
    label = _self_cluster(c, cl)
    c.execute("UPDATE claims SET ref=? WHERE id=?", (label, cl["id"]))
    members = c.execute("SELECT * FROM claims WHERE state='staged-self' AND ref=? ORDER BY id", (label,)).fetchall()
    loops = sorted({m["loop"] for m in members})
    if len(loops) < claims.SELF_LOOPS or c.execute(
            "SELECT 1 FROM outbox WHERE kind='notify' AND json_extract(payload, '$.reason')=?"
            " AND json_extract(payload, '$.cluster')=?", (SELF_REASON, label)).fetchone():
        return
    try:
        root = int(label.split(":c", 1)[1])
        issue = _self_issue(c, members)
        _write_json(root, SELF_ISSUE, issue)
        path = os.path.join(claim_dir(root), SELF_ISSUE)
        post.outbox_add(c, "notify", cl["loop"], {
            "loop": cl["loop"], "reason": SELF_REASON, "cluster": label, "claims": [m["id"] for m in members],
            "loops": loops, "title": issue["title"], "body": issue["body"],
            "text": f"{SELF_REASON}: cluster {label} spans {len(loops)} loops; issue text in {path}"})
        _event(c, cl, SELF_REASON, f"cluster {label} spans {len(loops)} loops; issue text in {path}")
    except (OSError, ValueError, KeyError, TypeError, Refused) as e:
        _event(c, cl, "claim-self-skipped", f"cluster {label}: {type(e).__name__}: {e}")


def _round_name(u):
    """The round in claim events: uN for a loop unit, claim<cid>-<try> for a claim-verify round."""
    if "role" in u.keys() and u["role"] == ROLE:
        return u["unit"].split("-", 2)[-1]
    return f"u{u['seq']}"


PLACEHOLDERS = ("{title}", "{body}", "{evidence}")
NO_RULE = ("", "none", "unset")


def _template(raw):
    """The brief template loop.auto_approve names: (text, EDIT/CREATE entries, ACCEPT command), or ValueError
    with the reason it cannot be used."""
    path = os.path.expanduser(raw)
    if not os.path.isabs(path):
        raise ValueError(f"loop.auto_approve {raw!r} is not an absolute path")
    try:
        with open(path) as f:
            text = f.read()
    except (OSError, UnicodeError) as e:
        raise ValueError(f"template {path} is unreadable: {getattr(e, 'strerror', None) or e}")
    lines = text.splitlines()
    fields = [x for x in lines if re.match(r"^(EDIT|CREATE|ACCEPT):", x)]
    if any(p in x for x in fields for p in PLACEHOLDERS):
        raise ValueError(f"template {path} has {{title}}, {{body}} or {{evidence}} in an EDIT, CREATE or ACCEPT line")
    entries = briefs.brief_paths(text)
    if not entries:
        raise ValueError(f"template {path} has no EDIT or CREATE entries")
    accepts = [x for x in lines if x.startswith("ACCEPT:")]
    if len(accepts) != 1:
        raise ValueError(f"template {path} needs exactly one ACCEPT line, has {len(accepts)}")
    accept = accepts[0][len("ACCEPT:"):].strip().strip("`").strip()
    if not accept:
        raise ValueError(f"template {path} has an empty ACCEPT line")
    return text, entries, accept


def _fill(text, claim):
    def indent(v):
        return "\n".join("  " + x for x in str(v).splitlines())
    vals = {k: indent(claim[k]) for k in ("title", "body", "evidence")}
    return re.sub(r"\{(title|body|evidence)\}", lambda m: vals[m.group(1)], text)


def _auto_approve(c, cl, loop, cfg, job, n, claim):
    """Loop.auto_approve (job decision 14): queue the proposed task claim from the brief template, within
    loop.max_auto_tasks_per_day; otherwise it stays proposed with a claim-auto-skipped event naming why. Never
    raises and never commits: it runs inside the collect transaction."""
    raw = (cfg["loop.auto_approve"] or "").strip()
    if raw in NO_RULE:
        return
    try:
        template, entries, accept = _template(raw)
        filled = _fill(template, claim)
        if briefs.brief_paths(filled) != entries:
            raise ValueError("the filled brief's EDIT/CREATE entries differ from the template's")
        try:
            cap = int(cfg["loop.max_auto_tasks_per_day"])
        except (TypeError, ValueError):
            raise ValueError(f"loop.max_auto_tasks_per_day {cfg['loop.max_auto_tasks_per_day']!r} is not a number")
        today = c.execute("SELECT COUNT(*) FROM events WHERE kind='claim-approved' AND detail LIKE 'claim %: auto:%'"
                          " AND ts LIKE ?", (core.now()[:10] + "%",)).fetchone()[0]
        new = claims.claim_next("proposed", "approve", {"kind": "task", "auto": True, "template": raw,
                                                        "auto_today": today, "max_auto": cap})
        if new == "proposed":
            raise ValueError(f"loop.max_auto_tasks_per_day {cap} reached ({today} auto approvals today)")
        path = briefs.brief_file(job, n, filled)
    except (OSError, ValueError) as e:
        _event(c, cl, "claim-auto-skipped", f"loop.auto_approve left it proposed: {e}")
        return
    _queue_task(c, cl, loop, job, n, filled, accept, path, new, "auto: ")


def _queue_task(c, cl, loop, job, n, brief, accept, path, new, how=""):
    """The queueing tail of approving a task claim, shared by `ork claim approve` and loop.auto_approve."""
    c.execute("UPDATE tasks SET brief_text=?, brief=?, accept=?, state='queued' WHERE job=? AND n=?",
              (brief, path, accept, job, n))
    core.event(c, job, f"T{n}", "task-queued", f"claim {cl['id']} approved")
    lid, _ = queue.loop_create(c, job, n, {}, "queued")
    depth = (loop["depth"] or 0) + 1
    c.execute("UPDATE loops SET depth=? WHERE id=?", (depth, lid))
    c.execute("INSERT INTO loop_queue(job, n, prio, ts) VALUES(?,?,0,?)", (job, n, core.now()))
    core.event(c, job, f"L{lid}", "loop-enqueued", f"T{n} prio 0 (claim {cl['id']} of L{loop['id']}, depth "
               f"{depth})")
    c.execute("UPDATE claims SET state=? WHERE id=?", (new, cl["id"]))
    _event(c, cl, "claim-approved", f"{how}{job} T{n} queued as L{lid}")
    return lid


def record_claims(c, lid, u, out):
    """I1, I6: store a collected round's claims; see the module doc."""
    got = [x for x in out.get("claims") or () if isinstance(x, dict)]
    if not got:
        return
    loop = _loop(c, lid)
    cfg = store.loop_cfg(c, loop)
    used = c.execute("SELECT COUNT(*) FROM claims WHERE loop=? AND (verdict IS NULL OR (verdict NOT LIKE ?"
                     " AND verdict NOT LIKE ?))", (lid, NOT_ADMITTED + "%", FETCH_FAILED + "%")).fetchone()[0]
    depth, max_depth = (loop["depth"] or 0) + 1, int(cfg["loop.claim_depth"])
    self_job = cfg["loop.self_job"]
    admitted = claims.admit_claims(got, budget=int(cfg["loop.claim_budget"]) - used, depth=depth,
                                   max_depth=max_depth, self_repo=cfg["loop.self_repo"] not in ("", "unset"))
    for claim, state in admitted:
        why = None
        if state == "refused":
            why = (f"depth {depth} is above loop.claim_depth {max_depth}" if depth > max_depth
                   else "target orkestra and loop.self_repo is unset")
        elif state == "staged-self":
            why = "target orkestra and loop.self_repo is unset"
        elif state == "over-budget":
            why = f"over loop.claim_budget {cfg['loop.claim_budget']}"
        elif claim["kind"] == "task" and claim["target"] == "orkestra" and not c.execute(
                "SELECT 1 FROM jobs WHERE id=?", (self_job,)).fetchone():
            state, why = "refused", f"target orkestra and loop.self_job {self_job} names no job"
        elif claim["kind"] == "issue":
            repo = os.path.expanduser(cfg["loop.self_repo"]) if claim["target"] == "orkestra" else \
                core.get_job(c, loop["job"])["repo"]
            if not (gitea.origin_parts(repo) if repo else None):
                state, why = "refused", "origin names no forge"
        cid = c.execute("INSERT INTO claims(loop, kind, target, title, body, evidence, state, verdict, ts)"
                        " VALUES(?,?,?,?,?,?,?,?,?)",
                        (lid, claim["kind"], claim["target"], claim["title"], claim["body"], claim["evidence"],
                         state, why and NOT_ADMITTED + why, core.now())).lastrowid
        cl = _claim(c, cid)
        _event(c, cl, {"refused": "claim-refused", "staged-self": "claim-staged"}.get(state, "claim-proposed"),
               f"{_round_name(u)} {claim['kind']} for {claim['target']}, {state}" + (f" ({why})" if why else ""))
        post.dossier_add(c, lid, "Claims", "ork", f"claim {cid} ({claim['kind']} for {claim['target']}, {state}"
                         + (f": {why}" if why else "") + f"): {claim['title']}")
        if state == "staged-self":
            stage_self(c, cl)
        if state != "proposed":
            continue
        if claim["kind"] == "issue":
            post.outbox_add(c, "forge", lid, {"loop": lid, "claim": cid, "op": "fetch"})
            continue
        job = loop["job"] if claim["target"] == "project" else self_job
        n = c.execute("SELECT COALESCE(MAX(n), 0) + 1 FROM tasks WHERE job=?", (job,)).fetchone()[0]
        c.execute("INSERT INTO tasks(job, n, title, role, model, after, accept, brief, state, uses, brief_text)"
                  " VALUES(?,?,?,'implement','sonnet','','',NULL,'proposed','',NULL)", (job, n, claim["title"]))
        c.execute("UPDATE claims SET task_n=? WHERE id=?", (n, cid))
        core.event(c, job, f"T{n}", "task", f"proposed by claim {cid} of L{lid}: {claim['title']}")
        pending_notice(c, lid, f"L{lid}: claim {cid} proposes {job} T{n}; `ork claim approve {cid} --brief <file>"
                       " --accept <cmd>` queues it")
        _auto_approve(c, cl, loop, cfg, job, n, claim)


post.RESULT_HOOKS.append(record_claims)


def _target(c, cl, loop, cfg):
    """The claim's target repo and its forge: target orkestra files on loop.self_repo (a checkout), project on
    the job's repo; Gitea when origin answers as Gitea, else GitHub through gh."""
    repo = os.path.expanduser(cfg["loop.self_repo"]) if cl["target"] == "orkestra" else \
        core.get_job(c, loop["job"])["repo"]
    parts = gitea.origin_parts(repo) if repo else None
    if not parts:
        raise core.Failed(f"{repo or 'no repo'}: origin names no forge")
    f = {"kind": "gitea" if gitea.is_gitea(repo) else "github", "repo": repo, "owner": parts[1],
         "name": parts[2], "slug": f"{parts[1]}/{parts[2]}"}
    if f["kind"] == "gitea":
        f["api"] = gitea.Gitea(repo)
    return f


def _gh(f, *args):
    code, out = pull.gh(*args, repo=f["repo"], check=False)
    if code:
        raise core.Failed(f"gh {' '.join(args[:2])} on {f['slug']} exit {code}: {core.tail(out, 3)}")
    return out


def _gh_json(f, *args):
    out = _gh(f, *args)
    try:
        return json.loads(out)
    except ValueError:
        raise core.Failed(f"gh {' '.join(args[:2])} on {f['slug']}: not JSON: {core.tail(out, 3)}")


def _gitea(f, method, path, data=None, ok=(200,)):
    status, body = f["api"].call(method, path, data)
    if status not in ok:
        msg = body.get("message", "") if isinstance(body, dict) else ""
        raise core.Failed(f"Gitea {method} {path} on {f['slug']}: HTTP {status} {msg}".rstrip())
    return body


def _visibility(f):
    if f["kind"] == "github":
        return str(_gh_json(f, "repo", "view", f["slug"], "--json", "visibility").get("visibility", "")).lower()
    return "private" if (_gitea(f, "GET", "") or {}).get("private") else "public"


def _search(f, title):
    """Open issues matching the title: [{number, title, url}]."""
    if f["kind"] == "github":
        rows = _gh_json(f, "issue", "list", "--repo", f["slug"], "--state", "open", "--search", title, "--json",
                        "number,title,url", "--limit", str(SEARCH_LIMIT))
    else:
        rows = [dict(x, url=x.get("html_url")) for x in _gitea(
            f, "GET", f"/issues?state=open&type=issues&limit={SEARCH_LIMIT}&q={urllib.parse.quote(title)}") or ()]
    return [{"number": int(x["number"]), "title": x.get("title") or "", "url": x.get("url") or ""} for x in rows]


def _label(f):
    """I4: the ork-found label, created when the target has none; Gitea label ids for the create."""
    if f["kind"] == "github":
        if claims.LABEL not in {x.get("name") for x in _gh_json(f, "label", "list", "--repo", f["slug"], "--json",
                                                                 "name", "--limit", "200")}:
            _gh(f, "label", "create", claims.LABEL, "--repo", f["slug"], "--color", "ededed", "--description",
                "found by an ork loop")
        return []
    have = {x.get("name"): x.get("id") for x in _gitea(f, "GET", "/labels?limit=200") or ()}
    if claims.LABEL not in have:
        have[claims.LABEL] = _gitea(f, "POST", "/labels", {"name": claims.LABEL, "color": "#ededed",
                                                           "description": "found by an ork loop"}, ok=(201,))["id"]
    return [have[claims.LABEL]]


def _create(f, title, body):
    ids = _label(f)
    if f["kind"] == "github":
        return _gh(f, *claims.gh_issue_create_argv(f["slug"], title, body)).strip().splitlines()[-1]
    out = _gitea(f, *claims.gitea_issue_create(f["owner"], f["name"], title, body, ids), ok=(201,))
    return out.get("html_url") or f"#{out['number']}"


def _comment(f, number, body, issues):
    if f["kind"] == "github":
        _gh(f, *claims.gh_issue_comment_argv(f["slug"], number, body))
    else:
        _gitea(f, *claims.gitea_issue_comment(f["owner"], f["name"], number, body), ok=(201,))
    return next((x["url"] for x in issues if x["number"] == number and x["url"]), f"#{number}")


def _root(c, cl, loop, cfg):
    """Where the evidence's paths are read: the loop worktree (else the job's repo), or loop.self_repo."""
    if cl["target"] == "orkestra":
        return os.path.expanduser(cfg["loop.self_repo"])
    wt = launch.loop_cwd(c, loop)
    return wt if os.path.isdir(wt) else core.get_job(c, loop["job"])["repo"]


def cited_files(root, evidence):
    """The `path:line[-line]` spans the evidence cites, read from root with a few lines around; a path outside
    root or inside .git is not read."""
    out, real = [], os.path.realpath(root)
    for m in list(CITE.finditer(evidence or ""))[:CITE_MAX]:
        rel, a = m.group(1), int(m.group(2))
        b = int(m.group(3) or a)
        p = os.path.realpath(os.path.join(real, rel))
        if not p.startswith(real + os.sep) or ".git" in os.path.relpath(p, real).split(os.sep):
            out.append({"path": rel, "lines": f"{a}-{b}", "error": "outside the repository"})
            continue
        try:
            with open(p, errors="replace") as fh:
                lines = fh.read().splitlines()
        except OSError as e:
            out.append({"path": rel, "lines": f"{a}-{b}", "error": e.strerror or type(e).__name__})
            continue
        lo, hi = max(1, a - CITE_AROUND), min(len(lines), b + CITE_AROUND, max(1, a - CITE_AROUND) + CITE_LINES - 1)
        out.append({"path": rel, "lines": f"{a}-{b}",
                    "text": "\n".join(f"{i}: {lines[i - 1]}" for i in range(lo, hi + 1))})
    return out


def note_lines(c, loop):
    """The lines of the user's and the orchestrator's notes to loop."""
    rows = c.execute("SELECT text FROM dossier WHERE loop=? AND author IN (?, ?)", (loop["id"], *post.NOTE_AUTHORS))
    return [ln for r in rows for ln in str(r["text"] or "").splitlines()]


def _claim_lines(c, loop):
    """What a claim must not quote: the lines of the notes, the title of the task and the project's memory entries."""
    lines = [r["title"] for r in c.execute("SELECT title FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"]))]
    lines += [r["text"] for r in c.execute("SELECT text FROM memory_entries WHERE project=?",
                                           (listing.project_name(c, loop["job"])[0],))]
    return note_lines(c, loop) + [ln for t in lines for ln in str(t or "").splitlines()]


def redactor(c, loop, cfg, lines=None):
    """I7 for this loop's claims: text -> text with absolute paths, the memory root, STATE, HIDDEN, the token
    values and any of lines removed; without lines, any line of the loop's notes, its request or its project's memory
    entries."""
    job = core.get_job(c, loop["job"])
    mem = cfg.get("memory.root", "unset")
    mem = None if mem in ("", "unset") else os.path.expanduser(mem)
    paths = [os.path.abspath(core.STATE), os.path.dirname(dirs.loop_hidden(loop["id"])), store.loop_sess(),
             listing.project_paths(cfg, *listing.project_name(c, loop["job"]))["dir"], job["repo"] or ""]
    if loop["attempt"]:
        paths.append(core.get_attempt(c, loop["attempt"])["wt"] or "")
    keys = []
    try:
        keys.append(launch.loop_auth_token(cfg))
    except (Refused, OSError):
        pass
    try:
        keys.append(gitea.gitea_env().get("GITEA_TOKEN", ""))
    except (Refused, OSError):
        pass
    notes = _claim_lines(c, loop) if lines is None else lines
    return lambda text: claims.redact(text, home=os.path.expanduser("~"), memory_root=mem, secrets=keys,
                                      user_note_lines=notes, paths=[p for p in paths if p])


def texts(c, cl, loop, cfg):
    """{title, body, comment} for the forge, redacted (I7); the body and the comment carry the loop id (I4)."""
    red = redactor(c, loop, cfg)
    tag = f"Found by ork loop L{loop['id']} (claim {cl['id']})."
    return {"title": red(cl["title"]),
            "body": red(f"{cl['body']}\n\nEvidence:\n{cl['evidence']}\n\n{tag}"),
            "comment": red(f"{tag} It looks like this issue:\n\n{cl['title']}\n\n{cl['body']}\n\n"
                           f"Evidence:\n{cl['evidence']}")}


def _ref_number(ref, slug):
    """The issue number a verdict's ref names (#12, o/r#12, .../o/r/issues/12, 12); None when it names none or
    names a repo other than slug."""
    ref = (ref or "").strip()
    m = re.match(r"([\w.-]+/[\w.-]+)?#(\d+)\b", ref) or re.search(r"([\w.-]+/[\w.-]+)/issues/(\d+)\b", ref) \
        or re.fullmatch(r"()(\d+)", ref)
    if not m or (m.group(1) and m.group(1).lower() != slug.lower()):
        return None
    return int(m.group(2))


def forge_fetch(c, cl):
    """The claim-verify input (I2): visibility, open issues matching the (redacted) title, cited files."""
    loop = _loop(c, cl["loop"])
    cfg = store.loop_cfg(c, loop)
    f = _target(c, cl, loop, cfg)
    ctx = {"forge": f["kind"], "repo": f["slug"], "visibility": _visibility(f),
           "issues": _search(f, texts(c, cl, loop, cfg)["title"]), "files": cited_files(_root(c, cl, loop, cfg),
                                                                                       cl["evidence"])}
    _write_json(cl["id"], CONTEXT, ctx)

    def after(c):
        if _claim(c, cl["id"])["state"] == "proposed":
            c.execute("UPDATE claims SET state='verifying' WHERE id=?", (cl["id"],))
    return (f"claim {cl['id']} fetched: {f['slug']} {ctx['visibility']}, {len(ctx['issues'])} open issue(s), "
            f"{len(ctx['files'])} cited file(s)"), after


def _duplicate_found(cl, f, num, issues):
    """D6: (detail, after(c)) for an approved new-issue claim whose fresh search found open issue `num`: nothing is
    posted; the claim goes back to confirmed-pending as a duplicate of it (verdict duplicate, ref its URL), the
    stale approval is removed so it cannot be replayed, and the user is told to re-approve."""
    ref = next((x["url"] for x in issues if x["number"] == num and x["url"]), f"#{num}")

    def after(c):
        cur = _claim(c, cl["id"])
        new = claims.claim_next(cur["state"], "duplicate-found", {"kind": "issue"})
        c.execute("UPDATE claims SET state=?, verdict='duplicate', ref=? WHERE id=?", (new, ref, cl["id"]))
        try:
            os.remove(os.path.join(claim_dir(cl["id"]), APPROVED))
        except FileNotFoundError:
            pass
        _event(c, cur, "claim-duplicate", f"duplicate of {ref} (#{num}) found before posting ({f['slug']}); {new}")
        post.dossier_add(c, cl["loop"], "Claims", "ork", f"claim {cl['id']} duplicate of {ref} found before "
                         f"posting; back to {new}")
        post.outbox_add(c, "notify", cl["loop"], {"loop": cl["loop"], "reason": "claim-duplicate", "text":
                        f"L{cl['loop']}: claim {cl['id']} is a duplicate of {ref}, found before posting;"
                        f" `ork claim approve {cl['id']}` shows the comment and needs your re-approval"})
    return f"claim {cl['id']}: duplicate of {ref} found before posting; back to confirmed-pending", after


def forge_post(c, cl):
    """I3, I4: comment on the open issue the claim duplicates (ork's own search, or the verdict's ref), else
    create the issue with label ork-found; an approved claim posts exactly what `ork claim approve` showed."""
    loop = _loop(c, cl["loop"])
    cfg = store.loop_cfg(c, loop)
    f = _target(c, cl, loop, cfg)
    if cl["state"] == "approved":
        d = _read_json(cl["id"], APPROVED)
        if d is None:
            raise core.Failed(f"claim {cl['id']} is approved but its {APPROVED} is missing")
        if d["action"] == "comment":
            issues = (_read_json(cl["id"], CONTEXT) or {}).get("issues") or []
            if _ref_number(cl["ref"], f["slug"]) == d["number"] and (cl["ref"] or "").startswith("http"):
                issues = issues + [{"number": d["number"], "url": cl["ref"]}]
            ref, verdict = _comment(f, d["number"], d["text"], issues), "duplicate"
        else:
            issues = _search(f, d["title"])
            hit = claims.find_duplicate(d["title"], issues)
            if hit is not None:
                return _duplicate_found(cl, f, hit, issues)
            ref, verdict = _create(f, d["title"], d["body"]), "confirmed"
    else:
        t = texts(c, cl, loop, cfg)
        issues = _search(f, t["title"])
        num = claims.find_duplicate(t["title"], issues)
        if num is None and cl["verdict"] == "duplicate":
            num = _ref_number(cl["ref"], f["slug"])
        if num is not None:
            ref, verdict = _comment(f, num, t["comment"], issues), "duplicate"
        else:
            ref, verdict = _create(f, t["title"], t["body"]), "confirmed"
    what = f"commented on {ref}" if verdict == "duplicate" else f"filed as {ref}"

    def after(c):
        cur = _claim(c, cl["id"])
        new = claims.claim_next(cur["state"], "filed", {"kind": "issue", "verdict": verdict})
        c.execute("UPDATE claims SET state=?, ref=? WHERE id=?", (new, ref, cl["id"]))
        _event(c, cur, "claim-filed", f"{what} ({f['slug']})")
        post.dossier_add(c, cl["loop"], "Claims", "ork", f"claim {cl['id']} {what}")
    return f"claim {cl['id']} {what}", after


def forge_row(c, r):
    """post.step_post's handler of an outbox forge row {loop, claim, op: fetch | post}: (detail, after(c))."""
    p = json.loads(r["payload"] or "{}")
    cl = _claim(c, p["claim"])
    want = {"fetch": ("proposed",), "post": ("confirmed", "duplicate", "approved")}[p["op"]]
    if cl["state"] not in want:
        return f"claim {cl['id']} is {cl['state']}: no {p['op']}", None
    return (forge_fetch if p["op"] == "fetch" else forge_post)(c, cl)


post.OUTBOX_KINDS["forge"] = forge_row


def forge_failed(c, r, detail):
    """post.row_failed's hook for a forge row failed for the last time (#84): a fetch row ends its claim if it is
    still proposed (rejected, verdict FETCH_FAILED + the error tail, freeing its loop.claim_budget slot). Runs in
    the caller's transaction; does not commit."""
    p = json.loads(r["payload"] or "{}")
    if p.get("op") != "fetch":
        return
    cl = c.execute("SELECT * FROM claims WHERE id=?", (p.get("claim"),)).fetchone()
    if cl is None or cl["state"] != "proposed":
        return
    new = claims.claim_next(cl["state"], "verified-rejected", {"kind": cl["kind"]})
    why = f"forge fetch failed {post.MAX_ATTEMPTS} times: {core.tail(detail, 3)}"
    c.execute("UPDATE claims SET state=?, verdict=? WHERE id=?", (new, FETCH_FAILED + why, cl["id"]))
    _event(c, cl, "claim-rejected", f"{new}, {why}")
    post.dossier_add(c, cl["loop"], "Claims", "ork", f"claim {cl['id']} {new}: {why}")


post.OUTBOX_FAILED["forge"] = forge_failed


def settle(c, cl, new):
    """Write the claim's new state: held waits for its loop (I4); confirmed-pending notifies (O3); confirmed and
    duplicate get their forge post row."""
    c.execute("UPDATE claims SET state=? WHERE id=?", (new, cl["id"]))
    if new == "held":
        _event(c, cl, "claim-held", f"until L{cl['loop']} is done, parked or cancelled")
    elif new == "confirmed-pending":
        _event(c, cl, "claim-pending", "public target: `ork claim approve` shows the text and posts it")
        pending_notice(c, cl["loop"], f"L{cl['loop']}: claim {cl['id']} waits for `ork claim approve {cl['id']}`"
                       " (public target)")
    elif new in ("confirmed", "duplicate"):
        post.outbox_add(c, "forge", cl["loop"], {"loop": cl["loop"], "claim": cl["id"], "op": "post"})


def release(c):
    """I4: held claims whose loop is done, parked or cancelled move on (run every tick)."""
    for cl in c.execute("SELECT cl.* FROM claims cl JOIN loops l ON l.id=cl.loop WHERE cl.state='held' AND"
                        f" l.state IN ({','.join('?' * len(ENDED))}) ORDER BY cl.id", ENDED).fetchall():
        settle(c, cl, claims.claim_next("held", "loop-ended", {"kind": "issue", "loop_running": False,
                                                                "needs_approval": needs_approval(cl["id"]),
                                                                "verdict": cl["verdict"]}))


def verify_paths(lid, cid, n):
    """(D, C, CACHE) of try n of claim cid's claim-verify round (design §4, under its loop's directories)."""
    name = f"claim{cid}-{n}"
    return (os.path.join(os.path.abspath(core.STATE), "loops", f"L{lid}", name),
            os.path.join(store.loop_sess(), f"L{lid}", name),
            os.path.join(dirs.loop_cache_root(), f"L{lid}", name))


def _tries(c, cid):
    return c.execute("SELECT * FROM loop_units WHERE loop IS NULL AND role=? AND seq=? ORDER BY id",
                     (ROLE, cid)).fetchall()


def open_rounds(c):
    return c.execute("SELECT * FROM loop_units WHERE loop IS NULL AND role=? AND outcome IS NULL", (ROLE,)).fetchall()


def verify_due(c):
    """Claim ids whose claim-verify round may start, oldest first: verifying, context fetched, no round open and
    fewer than TRIES rounds so far."""
    out = []
    for (cid,) in c.execute("SELECT id FROM claims WHERE state='verifying' ORDER BY id").fetchall():
        tries = _tries(c, cid)
        if len(tries) < TRIES and all(u["outcome"] for u in tries) and _read_json(cid, CONTEXT) is not None:
            out.append(cid)
    return out


def render_context(ctx):
    issues = "\n".join(f"- #{x['number']} {x['title']} {x['url']}".rstrip() for x in ctx["issues"]) or "(none)"
    files = "\n\n".join(f"--- {x['path']}:{x['lines']}\n" + (x.get("text") if "text" in x else f"({x['error']})")
                        for x in ctx["files"]) or "(none)"
    return (f"forge: {ctx['forge']} {ctx['repo']}\nvisibility: {ctx['visibility']}\n"
            f"open issues matching the title:\n{issues}\ncited files:\n{files}")


def verify_start(c, cid, prof):
    """Start claim cid's claim-verify round (design §4 launch, read-only settings, no network); commits before
    the launch, as launch.loop_launch does. True when a round started."""
    cl = _claim(c, cid)
    loop = _loop(c, cl["loop"])
    lid, cfg = loop["id"], store.loop_cfg(c, loop)
    tries = _tries(c, cid)
    prev, n = (tries[-1] if tries else None), len(tries) + 1
    D, C, cache = verify_paths(lid, cid, n)
    wt = launch.loop_cwd(c, loop)
    if not os.path.isdir(wt):
        wt = core.get_job(c, loop["job"])["repo"]
    launch.round_agent_files(c, loop, wt)
    token, session, unit = secrets.token_hex(16), str(uuid.uuid4()), dirs.unit_name(f"L{lid}-claim{cid}-{n}")
    model = cfg[f"loop.{ROLE}.model"]
    claim_text = f"kind: issue\ntarget: {cl['target']}\ntitle: {cl['title']}\nbody:\n{cl['body']}"
    prompt = build_prompt(ROLE, {"loop": lid, "unit": f"claim{cid}-{n}", "proposed": inputs.proposed(c, lid, cid),
                                 "claim": {"claim": claim_text, "evidence": cl["evidence"],
                                           "forge": render_context(_read_json(cid, CONTEXT))}},
                          int(cfg["loop.context_budget"]))
    if prev is not None and prev["outcome"] == "invalid":
        prompt += ("\n\n## VALIDATION ERRORS (L4)\nork rejected your previous result for this round. Return a "
                   f"result without these errors:\n{prev['error']}")
    env = launch.loop_round_env(cfg, C, cache, token)
    settings = settings_mod.loop_settings(c, loop, cfg, ROLE, wt, cache, C, unit, token)
    argv = launch.round_argv(cfg, ROLE, model=model, effort=cfg[f"loop.{ROLE}.effort"], session=session,
                            settings=os.path.join(C, "settings.json"), budget_usd=cfg["budget.round_usd"],
                            schema=load_schema(ROLE))
    t = int(float(cfg["loop.round_timeout_min"]) * 60)
    dirs.fresh_unit_dir(D)
    for p in (C, *(os.path.join(cache, x) for x in ("cli", "tmp", "pip", "uv", "npm"))):
        os.makedirs(p, exist_ok=True)
    with open(os.path.join(D, "prompt.txt"), "w") as f:
        f.write(prompt)
    with open(os.path.join(C, "settings.json"), "w") as f:
        json.dump(settings, f, indent=1)
    srun = [os.environ.get("ORK_SYSTEMD_RUN", "systemd-run"), "--user", "--scope",
            f"--slice={cfg['admission.slice']}", f"--unit={unit}", "-p", f"RuntimeMaxSec={t + 60}",
            *systemd.memory_args(cfg),
            *launch.loop_wrapper(env, D, wt, cfg["loop.timeout_bin"], t,
                                launch.loop_round_command(argv, c=c, loop=loop, cfg=cfg, role=ROLE, wt=wt, tmp=cache,
                                                         C=C, env=env))]
    c.execute("INSERT INTO loop_units(loop, seq, kind, role, model, session, unit, dir, token, started, retry_of,"
              " runner_build) VALUES(NULL,?,'round',?,?,?,?,?,?,?,?,?)",
              (cid, ROLE, model, session, unit, D, token, store.loop_ts(store.loop_clock()), prev and prev["id"],
               core.runner_build()))
    if prev is not None:
        _event(c, cl, "unit-retry", f"claim-verify try {n} after {prev['outcome']}")
    _event(c, cl, "unit-start", f"claim-verify try {n} {model} session {session}")
    c.commit()
    systemd.loop_spawn(srun, D)
    return True


def verify_collect(c, prof):
    """Collect finished claim-verify rounds (§4 classification, schema validation), charge their spend to the
    day and to the claim's loop (B1), and apply the verdict; a second failed try rejects the claim."""
    for u in open_rounds(c):
        D, rc, result, usd, tokens, r = u["dir"], (store.loop_read(u["dir"], "rc") or "").strip(), None, 0.0, 0, None
        if not rc:
            gone = collect.loop_unit_gone(u, prof)
            if gone is None:
                continue
            outcome, err = gone
        else:
            code = int(rc) if rc.lstrip("-").isdigit() else None
            outcome, r, err = collect.classify_round(store.loop_read(D, "out.json"), store.loop_read(D, "err.log"),
                                                   code)
            outcome, err = systemd.memory_outcome(D, outcome, err)
            usd, tokens = collect.loop_usage(r)
            if outcome == "ok":
                result = r["structured_output"]
                errs = validate_result(ROLE, result, {})
                if errs:
                    outcome, err = "invalid", "\n".join(errs)
        cl = _claim(c, u["seq"])
        loop = _loop(c, cl["loop"])
        shutil.rmtree(verify_paths(loop["id"], cl["id"], len(_tries(c, cl["id"])))[2], ignore_errors=True)
        peak = (store.loop_read(D, "peak") or "").strip()
        c.execute("UPDATE loop_units SET outcome=?, ended=?, usd=?, tokens=?, peak_bytes=?, error=? WHERE id=?",
                  (outcome, store.loop_ts(store.loop_clock()), usd, tokens, int(peak) if peak.isdigit() else None,
                   err or None, u["id"]))
        usage = None if outcome in ("lost", "timeout") and not usd and not tokens else {"usd": usd, "tokens": tokens}
        usd, tokens = admission.charge(usage, queue.frozen(loop) or {})
        c.execute("INSERT INTO spend(day, usd, tokens) VALUES(?,?,?) ON CONFLICT(day) DO UPDATE SET"
                  " usd=COALESCE(usd, 0)+excluded.usd, tokens=COALESCE(tokens, 0)+excluded.tokens",
                  (listing.spend_day(store.loop_clock()), usd, tokens))
        c.execute("UPDATE loops SET usd=COALESCE(usd, 0)+?, tokens=COALESCE(tokens, 0)+? WHERE id=?",
                  (usd, tokens, loop["id"]))
        kind = {"lost": "unit-lost", "timeout": "timeout", "invalid": "invalid-result",
                "budget-hit": "budget-hit"}.get(outcome, "unit-end")
        _event(c, cl, kind, f"claim-verify {outcome}" + (f": {core.tail(err, 3)}" if err else ""))
        for d in collect.loop_denials(r)[1]:
            _event(c, cl, "permission-denied", f"claim-verify {d}")
        if outcome == "ok":
            record_claims(c, loop["id"], u, mutation.leak_filter(c, loop, u, r))
        if cl["state"] != "verifying":
            continue
        if outcome != "ok":
            if len(_tries(c, cl["id"])) >= TRIES:
                c.execute("UPDATE claims SET state='rejected', verdict=? WHERE id=?", (f"unverified: {outcome}",
                                                                                      cl["id"]))
                _event(c, cl, "claim-verified", f"rejected: claim-verify {outcome} on its last try")
            continue
        verdict, ref = result["verdict"], result["ref"].strip()
        c.execute("UPDATE claims SET verdict=?, ref=? WHERE id=?", (verdict, ref or None, cl["id"]))
        _event(c, cl, "claim-verified", verdict + (f" ({ref})" if ref else ""))
        post.dossier_add(c, loop["id"], "Claims", f"claim-verify@{u['model']}",
                         f"claim {cl['id']} {verdict}" + (f" ({ref})" if ref else "") + f": {result['proof']}")
        settle(c, cl, claims.claim_next("verifying", f"verified-{verdict}", {
            "kind": "issue", "loop_running": loop["state"] not in ENDED, "needs_approval": needs_approval(cl["id"])}))


def cmd_claim_list(a):
    c = schema.db()
    q, args = "SELECT * FROM claims", ()
    if a.loop:
        q, args = q + " WHERE loop=?", (queue.loop_id(a.loop),)
    rows = c.execute(q + " ORDER BY id", args).fetchall()
    for r in rows:
        extra = (f" T{r['task_n']}" if r["task_n"] else "") + (f" {r['ref']}" if r["ref"] else "") + \
            (f" [{r['verdict']}]" if r["verdict"] else "")
        print(f"{r['id']} L{r['loop']} {r['kind']} {r['target']} {r['state']}{extra}: {' '.join(r['title'].split())}")
    if not rows:
        print("no claims")


def _task_job(cl, loop, cfg):
    return loop["job"] if cl["target"] == "project" else cfg["loop.self_job"]


def cmd_claim_approve(a):
    """I5, I7: a proposed task claim is queued as a loop one level deeper (brief with EDIT/CREATE lines and an
    ACCEPT required); a confirmed-pending issue claim prints its redacted text and is posted by the next post step."""
    brief = None
    if a.brief:
        with open(a.brief) as f:
            brief = f.read()
    with core.locked():
        c = schema.db()
        cl = _claim(c, a.id)
        loop = _loop(c, cl["loop"])
        cfg = store.loop_cfg(c, loop)
        if cl["kind"] == "issue":
            if a.brief or a.accept:
                raise Usage(f"claim {cl['id']} is an issue claim: --brief and --accept are for task claims")
            if cl["state"] != "confirmed-pending":
                raise Refused(f"claim {cl['id']} is {cl['state']}; only a confirmed-pending issue claim is approved")
            t = texts(c, cl, loop, cfg)
            if cl["verdict"] == "duplicate":
                slug = (_read_json(cl["id"], CONTEXT) or {}).get("repo") or ""
                num = _ref_number(cl["ref"], slug)
                if num is None:
                    raise Refused(f"claim {cl['id']}: the duplicate verdict's ref {cl['ref']!r} names no issue of "
                                  f"{slug or 'the target'}; `ork claim refuse {cl['id']}` drops it")
                d = {"action": "comment", "number": num, "text": t["comment"]}
                what = f"a comment on #{num}"
            else:
                d = {"action": "create", "title": t["title"], "body": t["body"],
                     "text": f"{t['title']}\n\n{t['body']}"}
                what = "a new issue"
            _write_json(cl["id"], APPROVED, d)
            new = claims.claim_next(cl["state"], "approve", {"kind": "issue"})
            c.execute("UPDATE claims SET state=? WHERE id=?", (new, cl["id"]))
            _event(c, cl, "claim-approved", "issue text approved as shown")
            post.outbox_add(c, "forge", cl["loop"], {"loop": cl["loop"], "claim": cl["id"], "op": "post"})
            c.commit()
            print(f"claim {cl['id']} approved; ork posts this text ({what}):\n\n{d['text']}")
            return
        if cl["state"] != "proposed":
            raise Refused(f"claim {cl['id']} is {cl['state']}; only a proposed task claim is approved")
        job, n = _task_job(cl, loop, cfg), cl["task_n"]
        task = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (job, n)).fetchone()
        if task["title"] != cl["title"]:
            raise Refused(f"claim {cl['id']}: {job} T{n} is now another task ({task['title']}); "
                          f"`ork claim refuse {cl['id']}` drops the claim")
        brief = brief if brief is not None else (task["brief_text"] or "")
        accept = a.accept if a.accept is not None else (task["accept"] or "")
        ok = bool(briefs.brief_paths(brief)) and bool(accept.strip())
        try:
            new = claims.claim_next("proposed", "approve", {"kind": "task", "brief_ok": ok})
        except ValueError as e:
            raise Refused(f"claim {cl['id']}: {e}: give --brief <file with EDIT/CREATE lines> and --accept <cmd>")
        path = briefs.brief_file(job, n, brief) if a.brief else task["brief"]
        lid = _queue_task(c, cl, loop, job, n, brief, accept, path, new)
        c.commit()
    print(f"claim {cl['id']} approved: {job} T{n} queued as L{lid}")


def cmd_claim_refuse(a):
    with core.locked():
        c = schema.db()
        cl = _claim(c, a.id)
        try:
            new = claims.claim_next(cl["state"], "refuse", {"kind": cl["kind"]})
        except ValueError:
            raise Refused(f"claim {cl['id']} is {cl['state']}; only a proposed, confirmed-pending or staged-self claim is refused")
        c.execute("UPDATE claims SET state=? WHERE id=?", (new, cl["id"]))
        why = a.reason or "refused by the user"
        if cl["kind"] == "task" and cl["task_n"]:
            loop = _loop(c, cl["loop"])
            job = _task_job(cl, loop, store.loop_cfg(c, loop))
            if c.execute("UPDATE tasks SET state='cancelled' WHERE job=? AND n=? AND state='proposed' AND title=?",
                         (job, cl["task_n"], cl["title"])).rowcount:
                core.event(c, job, f"T{cl['task_n']}", "task-cancelled", f"claim {cl['id']} refused")
        _event(c, cl, "claim-refused", why)
        post.dossier_add(c, cl["loop"], "Claims", "ork", f"claim {cl['id']} refused: {why}")
        c.commit()
    print(f"claim {cl['id']} refused")
