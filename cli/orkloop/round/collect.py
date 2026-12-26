"""What a finished round gave: classify, usage, contract, next unit."""
import json
import os
import re
import shutil
import subprocess

from . import dirs, inputs, launch, prompt
from ..loop import store, systemd
from ..state import core
from ..step import after, mutation, redphase, start
from ..loop.admission import loop_budget_hit
from ..loop.phase import loop_transition
from .prompt import scope_command, validate_result
from ..guards.guards import find_markers
from ..sandbox.isolation import git_safe_args


COMPACTED = ".ork-compacted"
LOOP_FILE_TOOLS = frozenset({"Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "Glob", "Grep"})
LOOP_RATE = re.compile(r"usage.?limit|rate.?limit|quota", re.I)
TOKEN_REFUSED = "loop.auth_token_file needs a new token, the provider refuses this one"
TOKEN_UNREAD = "loop.auth_token_file is empty or cannot be read"
NO_TOKEN = re.compile(r"^ork: (?:cannot open the agent token file|the agent token file is empty)$", re.M)
LOOP_POLICY = re.compile(r"polic|safety|refus", re.I)
LOOP_NO_SANDBOX = re.compile(r"sandbox required but unavailable|sandbox unavailable detail:"
                             r"|sandbox\.failIfUnavailable=false to allow unsandboxed execution"
                             r"|the sandbox cannot run on this machine yet", re.I)
LOOP_NO_SANDBOX_BWRAP = re.compile(r"^bwrap: .*", re.M)
LOOP_NO_SANDBOX_RESULT = re.compile(r"^[ \t]*(?:error:[ \t]*)?(?:" + LOOP_NO_SANDBOX.pattern + ")", re.I | re.M)


def loop_json(text):
    """The CLI's result object in out.json: the whole text, else the last line or the outermost {...} that
    parses as a JSON object (output wrapped in noise); None when nothing does. An escaped surrogate without its
    pair (\\ud800) becomes "?": SQLite and UTF-8 files take no text that holds one (#258)."""
    cands = [text, *reversed(text.splitlines())]
    i, j = text.find("{"), text.rfind("}")
    if 0 <= i < j:
        cands.append(text[i:j + 1])
    for t in cands:
        try:
            v = json.loads(t)
        except ValueError:
            continue
        if isinstance(v, dict):
            if "\\ud" in t.lower():
                v = json.loads(json.dumps(v, ensure_ascii=False).encode("utf-8", "replace"))
            return v
    return None


def classify_round(out, err, rc):
    """Design §4's classification table, rows in order, before schema validation: (outcome, result object or
    None, detail). rc 124/137 is the wrapper's timeout; 125 without output and with a line of launch.ROUND_TOKEN_* is a
    token file without a token, which waits like a token that the provider refuses; "ok" means the structured output is validated next.
    No-sandbox phrases count anywhere in stderr and terminal_reason, but in the result only at the start of a line."""
    if rc in (124, 137):
        return "timeout", None, f"timeout(1) exit {rc}"
    if rc == 125 and not (out or "").strip() and NO_TOKEN.search(err or ""):
        return "provider-limit", None, TOKEN_UNREAD
    r = loop_json(out or "")
    d = r or {}
    term = str(d.get("terminal_reason") or "")
    if d.get("subtype") == "success" and "structured_output" in d:
        denied = loop_denials(r)[0]
        if denied:
            return "failed", r, "permission_denials: " + "; ".join(denied)
        return "ok", r, ""
    if d.get("subtype") == "error_max_budget_usd":
        return "budget-hit", r, "error_max_budget_usd"
    status = str(d.get("api_error_status"))
    if (status == "429" or re.fullmatch(r"5[0-9]{2}", status) or d.get("api_error") == "connection_failed"
            or LOOP_RATE.search(term)):
        return "provider-limit", r, f"api_error_status {d.get('api_error_status')}; {term}".strip()
    if d.get("safety_stops") or d.get("stop_reason") == "refusal" or LOOP_POLICY.search(term):
        return "policy", r, json.dumps({k: d.get(k) for k in ("safety_stops", "stop_reason", "terminal_reason")})
    if status == "401" or (status == "403" and d.get("api_error") == "token_revoked"):
        return "provider-limit", r, f"{TOKEN_REFUSED} ({status}): {core.tail(str(d.get('result') or term), 1)[:300]}"
    m = (LOOP_NO_SANDBOX.search("\n".join([err or "", term])) or LOOP_NO_SANDBOX_BWRAP.search(err or "")
         or LOOP_NO_SANDBOX_RESULT.search(str(d.get("result") or "")))
    if m:
        return "no-sandbox", r, m.group(0).strip()
    return "failed", r, f"exit {rc}; " + ("is_error" if d.get("is_error") else "no JSON result" if r is None
                                         else "no structured_output") + (f"; {core.tail(err, 3)}" if err else "")


def limit_named(detail):
    """Whether the detail of a provider-limit outcome names a limit; one without a token cause is else an outage."""
    return detail.startswith("api_error_status 429") or bool(LOOP_RATE.search(detail))


def own_output(tool, paths, session):
    """Whether a refused call is a Read of an output that the CLI stored for this session (#468): the CLI tells the
    model to read <config dir>/projects/<cwd>/<session>/tool-results/<file>, and the deny rule on the sessions dir
    refuses it."""
    m = re.fullmatch(r"/.+/projects/[^/]+/([^/]+)/tool-results/[^/]+", paths[0]) if len(paths) == 1 else None
    return bool(tool == "Read" and m and m.group(1) == session and os.path.normpath(paths[0]) == paths[0])


def loop_denials(r):
    """The CLI result's permission_denials as (file, other) lists of `<tool> <what>` lines (#89): <what> is the
    tool_input values whose key ends in `path`, else its command, else the whole tool_input. D19: only a denied
    file tool (LOOP_FILE_TOOLS) fails a round; the rest (Bash deny rules: git commit, ork.py, ...; own_output)
    are expected guard hits that loop_collect records as permission-denied events."""
    d = r if isinstance(r, dict) else {}
    file, other = [], []
    for x in d.get("permission_denials") or ():
        if not isinstance(x, dict):
            other.append(str(x))
            continue
        inp = x.get("tool_input") if isinstance(x.get("tool_input"), dict) else {}
        paths = [str(v) for k, v in inp.items() if str(k).endswith("path") and v]
        what = ", ".join(paths) or str(inp.get("command") or "") or json.dumps(inp, sort_keys=True)
        tool = x.get("tool_name") or "?"
        fails = tool in LOOP_FILE_TOOLS and not own_output(tool, paths, d.get("session_id"))
        (file if fails else other).append(f"{tool} {what}")
    return file, other


def loop_usage(r):
    """(usd, tokens) the CLI reported."""
    d = r if isinstance(r, dict) else {}
    usd = d.get("total_cost_usd")
    usage = d.get("usage") if isinstance(d.get("usage"), dict) else {}
    tokens = sum(v for k, v in usage.items() if k.endswith("_tokens") and isinstance(v, int)
                 and not isinstance(v, bool))
    return (float(usd) if isinstance(usd, (int, float)) and not isinstance(usd, bool) else 0.0), tokens


def file_scope(k):
    """Whether criterion k is about which files the change touches (#279, #301): its proof is cmd or manual and
    the first backticked span of its how is a git status or git diff command (git diff --no-index compares two
    files, not the change); a cmd criterion whose how has no backticked span counts too when it names git status
    or git diff in prose."""
    return k.get("proof") in ("cmd", "manual") and scope_command(k.get("how"), prose=k["proof"] == "cmd")


def scope_criteria(criteria):
    """The criteria with each file-scope one counted as manual and marked scope (#279); the others as they are."""
    return [dict(k, proof="manual", scope=True) if file_scope(k) else k for k in criteria]


def loop_contract(c, lid):
    """The structured output of the loop's last accepted contract round, or None. With TDD on (as loop_state
    reads it) each file-scope criterion comes back as manual with scope true (#279)."""
    u = c.execute("SELECT dir FROM loop_units WHERE loop=? AND role='contract' AND outcome='ok' ORDER BY seq DESC"
                  " LIMIT 1", (lid,)).fetchone()
    out = u and (loop_json(store.loop_read(u["dir"], "out.json") or "") or {}).get("structured_output")
    if not isinstance(out, dict) or not isinstance(out.get("criteria"), list):
        return out
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if loop is None:
        return out
    base = c.execute("SELECT 1 FROM baseline WHERE loop=?", (lid,)).fetchone() is not None
    return dict(out, criteria=scope_criteria(out["criteria"])) if store.loop_tdd(store.loop_cfg(c, loop), base) else out


def loop_contract_text(contract):
    if not contract:
        return ""
    lines = [f"{k['id']} [{k['proof']}{', generatable' if k['generatable'] else ''}"
             f"{', file scope' if k.get('scope') else ''}] {k['text']} (how: {k['how']})"
             for k in contract["criteria"]]
    return "\n".join(lines + [f"deps: {d['file']}: {d['change']}" for d in contract.get("deps", [])])


def loop_ctx(c, loop):
    """validate_result's ctx for this loop; test_ids are the ids of the last verify report (T9), markers the
    loop's T11 marker set."""
    contract = loop_contract(c, loop["id"]) or {}
    return {"criteria": [k["id"] for k in contract.get("criteria", [])],
            "open_blockers": [f.get("id") for f in loop["open_blockers"]], "tdd": loop["tdd"],
            "test_ids": sorted((inputs.last_verify(c, loop["id"]) or {}).get("visible", {})),
            "markers": redphase.loop_markers(loop["id"]), "base_branch": core.get_job(c, loop["job"])["base"] or "",
            "open_findings": [f["id"] for f in loop["carried"]]}


def loop_result_event(role, r, loop):
    """The design §3 event a valid result reports; a challenge, review-block and judged update loop["open_blockers"]. An acceptance
    is met only when every criterion is, whatever request_met says. The first one at a commit that cannot tell a
    criterion gets a second look (inputs.looks); one that cannot tell only the request does not. The first challenge sends every
    finding back to the brief round; after it only one that blocks stops the way to the contract."""
    if r["status"] == "question":
        return "question"
    if role == "brief":
        return "brief-done" if r["status"] == "done" else "brief-no"
    if role == "challenge":
        back = r["findings"] if loop["challenges"] < 2 or inputs.blocking(r["findings"]) else []
        loop["open_blockers"] = back
        return "challenge-block" if back else "challenge-pass"
    if role == "green":
        return "green-blocked" if r["status"] == "blocked" else "green-disputes" if r["disputes"] else "green-done"
    if role == "review":
        if prompt.review_verdict(r) == "pass":
            return "review-pass"
        loop["open_blockers"] = [f for f in r["findings"] if f.get("blocks")]
        return "review-block"
    if role == "acceptance":
        met, results = r["request_met"], {k["result"] for k in r["per_criterion"]}
        if "not met" in results or met == "not met" and "cannot tell" in results:
            return "acceptance-not-met"
        if "cannot tell" in results and loop["looks"] < 2:
            return "acceptance-look-again"
        if "cannot tell" in results or met == "cannot tell":
            return "acceptance-cannot-tell"
        return "acceptance-met" if met == "met" else "acceptance-request-gap"
    if role == "judge":
        over = {x["finding_id"] for x in r["rulings"] if x["ruling"] == "overruled"}
        loop["open_blockers"] = [f for f in loop["open_blockers"] if f.get("id") not in over]
        return "judged"
    return {"contract": "contract-done", "red": "red-done", "distill": "distilled"}[role]


def round_why(role, r):
    """What a valid result says, when it parks the loop: its questions, why the issue is nothing for a loop, why green is
    blocked, the blocking findings (of a challenge the others behind them), what acceptance did not find met, or the rulings."""
    if r["status"] == "question":
        return " ".join(r.get("questions") or ())
    if role == "brief":
        return r.get("reason")
    if role == "challenge":
        return " ".join(map(inputs.finding_head, sorted(r["findings"], key=lambda f: not inputs.blocking([f]))))
    if role == "review":
        return " ".join(f"{f['id']}: {f['text']}" for f in r["findings"] if f.get("blocks"))
    if role == "acceptance":
        return " ".join([r["evidence"], *(f"{k['id']} {k['result']}: {k['evidence']}" for k in r["per_criterion"]
                                          if k["result"] != "met")])
    if role == "judge":
        return " ".join(f"{x['finding_id']} {x['ruling']}: {x['reason']}" for x in r["rulings"])
    return r.get("summary")


def provider_wait(c, loop, u):
    """Put the loop into waiting:provider after its unit u, a round or a commit step without a token."""
    c.execute("UPDATE loops SET state='waiting:provider', wait_since=?, wait_kind='provider', updated=? WHERE id=?",
              (core.now(), core.now(), loop["id"]))
    core.event(c, loop["job"], f"L{loop['id']}", "provider-wait", f"u{u['seq']}")


def loop_after(c, lid, u, outcome, result):
    """Advance the loop with a collected round: a valid result moves it along design §3; policy and no-sandbox
    park it (S3); provider-limit, also a refused agent token, waits (B1); a retryable outcome is retried once, the
    second parks. A round is held until every one of its round_steps passed."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if loop["state"] != "running" or launch.round_step(c, loop, u):
        return
    ref = f"L{lid}"
    if outcome == "provider-limit":
        provider_wait(c, loop, u)
        return
    cfg = store.loop_cfg(c, loop)
    st = store.loop_state(c, loop, cfg)
    if outcome == "ok":
        result = inputs.checked(u, result)
        ev = loop_result_event(u["role"], result, st)
        inputs.recorded(c, loop, u, result, ev, st)
        detail = round_why(u["role"], result)
    elif outcome in ("policy", "no-sandbox"):
        ev, detail = outcome, u["error"]
        core.event(c, loop["job"], ref, "policy-park" if outcome == "policy" else "no-sandbox", f"u{u['seq']}")
    else:
        chain, uid = [], u["id"]
        while uid:
            r = c.execute("SELECT outcome, retry_of FROM loop_units WHERE id=?", (uid,)).fetchone()
            chain.append(r["outcome"])
            uid = r["retry_of"]
        if chain.count(outcome) < 2:
            return
        ev = f"{outcome}-twice"
        detail = f"u{u['seq']} {u['role']}: {core.tail(u['error'] or '', 3)}"
    store.loop_apply(c, loop, loop_transition(st, ev, cfg), detail)


def loop_unit_gone(u, prof):
    """A unit without rc (design §4): None while it may still finish (younger than loop.launch_grace_s, or its
    scope active) or while systemctl cannot say (show failed), else (outcome, error): timeout when systemd says
    Result=timeout (then reset-failed), else lost. Before lost, a second look asks in this order for a waiting
    start job, then the scope again, then rc again, and gives None when any of them shows the unit: a job that is
    gone has made its scope active, or the unit has ended with rc."""
    if store.loop_clock() - store.loop_epoch(u["started"]) < float(store.loop_live(prof, "loop.launch_grace_s")):
        return None
    active, timed_out = systemd.loop_scope(u["unit"])
    if active is not False:
        return None
    if timed_out:
        for name in (f"{u['unit']}.scope", u["unit"]):
            systemd.loop_systemctl("reset-failed", name)
        return "timeout", "no rc and the scope is failed with Result=timeout"
    if (systemd.loop_waiting_job(u["unit"]) or systemd.loop_scope(u["unit"])[0] is not False
            or (store.loop_read(u["dir"], "rc") or "").strip()):
        return None
    systemd.memory_gone(u["unit"], u["dir"])
    return systemd.memory_outcome(u["dir"], "lost", systemd.loop_lost_error(u))


def unit_gone(u, prof):
    """loop_unit_gone, with ("ended", None) for a unit that `ork loop pause --now` asked systemd to end: at once when
    the command saw it gone."""
    if u["ending"] == "gone":
        return "ended", None
    gone = loop_unit_gone(u, prof)
    return ("ended", None) if gone and u["ending"] else gone


def loop_collect(c, lid, prof):
    """Reconcile and collect loop L<id>'s open units (design §15): steps go to after.step_collect_unit; a round
    with D/rc -> classify (§4), validate (L4), advance; a round without rc -> loop_unit_gone. Before the round's
    CACHE is deleted, its compaction marker (D13) sets compacted and writes a compacted event."""
    for u in c.execute("SELECT * FROM loop_units WHERE loop=? AND outcome IS NULL ORDER BY seq", (lid,)).fetchall():
        if u["kind"] == "step":
            after.step_collect_unit(c, lid, u, prof)
            continue
        D, rc, result, usd, tokens, r = u["dir"], store.loop_read(u["dir"], "rc"), None, 0.0, 0, None
        if not (rc or "").strip():
            gone = unit_gone(u, prof)
            if gone is None:
                continue
            outcome, err = gone
            if outcome == "ended":
                r = loop_json(store.loop_read(u["dir"], "out.json") or "")
                usd, tokens = loop_usage(r)
        else:
            code = int(rc) if rc.strip().lstrip("-").isdigit() else None
            outcome, r, err = classify_round(store.loop_read(D, "out.json"), store.loop_read(D, "err.log"), code)
            outcome, err = systemd.memory_outcome(D, outcome, err)
            usd, tokens = loop_usage(r)
            if outcome == "ok":
                loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
                result = r["structured_output"]
                errs = validate_result(u["role"], result, loop_ctx(c, store.loop_state(c, loop, store.loop_cfg(c, loop))))
                if errs:
                    outcome, err = "invalid", "\n".join(errs)
                else:
                    result = mutation.leak_filter(c, loop, u, r)
                    if u["role"] == "review":
                        result = take_findings(c, loop, u, r, result)
            if u["ending"] and outcome != "ok":
                outcome, err = "ended", None
        row = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
        job = row["job"]
        file_denied, other_denied = loop_denials(r)
        if outcome == "failed" and file_denied:
            inputs.dossier_add(c, lid, "Rounds", "ork", f"u{u['seq']} {u['role']} failed: {err}", u["id"])
        for d in other_denied:
            core.event(c, job, f"L{lid}", "permission-denied", f"u{u['seq']} {u['role']} {d}")
        if u["role"] in launch.LOOP_WRITE_ROLES:
            wt = launch.loop_cwd(c, row)
            if os.path.isdir(wt):
                launch.round_cli_stubs(wt)
        cache = dirs.loop_unit_paths(lid, u["seq"])[2]
        marker = os.path.join(dirs.loop_round_tmp(lid, u["role"], cache), COMPACTED)
        if os.path.lexists(marker):
            os.remove(marker)
            if not u["compacted"]:
                c.execute("UPDATE loop_units SET compacted=1 WHERE id=?", (u["id"],))
                core.event(c, job, f"L{lid}", "compacted", f"u{u['seq']} {u['role']}")
        start._unlock_folders(cache)
        shutil.rmtree(cache, ignore_errors=True)
        if u["role"] == "red":
            shutil.rmtree(os.path.join(dirs.loop_hidden(lid), ".tmp"), ignore_errors=True)
        peak = (store.loop_read(D, "peak") or "").strip()
        c.execute("UPDATE loop_units SET outcome=?, ended=?, usd=?, tokens=?, peak_bytes=?, error=? WHERE id=?",
                  (outcome, store.loop_ts(store.loop_clock()), usd, tokens, int(peak) if peak.isdigit() else None, err or None,
                   u["id"]))
        c.execute("UPDATE loops SET usd=COALESCE(usd, 0)+?, tokens=COALESCE(tokens, 0)+?,"
                  " total_rounds=COALESCE(total_rounds, 0)+?, updated=? WHERE id=?",
                  (usd, tokens, 0 if outcome in ("provider-limit", "ended") else 1, core.now(), lid))
        kind = {"lost": "unit-lost", "timeout": "timeout", "invalid": "invalid-result",
                "budget-hit": "budget-hit", "ended": "unit-ended"}.get(outcome, "unit-end")
        core.event(c, job, f"L{lid}", kind, f"u{u['seq']} {u['role']} {outcome}" + (f": {core.tail(err, 3)}" if err else ""))
        if outcome == "ended":
            continue
        loop_after(c, lid, c.execute("SELECT * FROM loop_units WHERE id=?", (u["id"],)).fetchone(), outcome, result)


def _git(repo, *args):
    p = subprocess.run(["git", *git_safe_args(), "--literal-pathspecs", "-C", repo, *args], capture_output=True)
    if p.returncode:
        raise core.Failed(f"git {args[0]} failed ({p.returncode}) in {repo}")
    return p.stdout


def _places(c, loop, findings):
    """(file, line) of each finding: as the reviewer gave them when the file is a regular file of the change that has
    that line at the reviewed commit, else (None, None)."""
    none = (None, None)
    given = [(f.get("file"), f.get("line")) for f in findings]
    given = [(file, line) if isinstance(file, str) and type(line) is int and line >= 1 else none for file, line in given]
    if all(x == none for x in given):
        return given
    try:
        repo, at = core.get_job(c, loop["job"])["repo"], core.get_attempt(c, loop["attempt"])
        head = loop["verified_head"] or at["head"]
        changed = set(_git(repo, "diff", "--no-renames", "--name-only", "-z", at["base_sha"], head, "--")
                      .decode("utf-8", "replace").split("\0"))
        lengths = {}
        for file in {file for file, _ in given if file and file in changed}:
            entry = _git(repo, "ls-tree", "-z", head, "--", file).split()
            if entry and entry[0] in (b"100644", b"100755"):
                lines = _git(repo, "cat-file", "blob", entry[2].decode()).split(b"\n")
                lengths[file] = len(lines) - (lines[-1] == b"")
    except (core.Failed, core.Refused, OSError, ValueError):
        return [none] * len(given)
    return [(file, line) if file in lengths and line <= lengths[file] else none for file, line in given]


def take_findings(c, loop, u, out, result):
    """Record the blocking findings of an accepted review with their places for ork snapshot, and give the result
    without the file and line of any finding, written back to D/out.json: what a reviewer put there goes into no
    prompt."""
    findings = result["findings"]
    blockers = [f for f in findings if f["blocks"]]
    markers = redphase.loop_markers(loop["id"])
    rows = []
    for f, (file, line) in zip(blockers, _places(c, loop, blockers)):
        if file is not None and markers and find_markers(file, markers):
            file, line = None, None
        rows.append({"id": f["id"], "text": f["text"], "file": file, "line": line})
    inputs.add_findings(c, loop["id"], u["seq"], rows)
    bare = [{k: v for k, v in f.items() if k not in ("file", "line")} for f in findings]
    if bare == findings:
        return result
    result = dict(result, findings=bare)
    path = os.path.join(u["dir"], "out.json")
    with open(path + ".tmp", "w") as f:
        json.dump(dict(out, structured_output=result), f)
    os.replace(path + ".tmp", path)
    return result


def loop_park_due(loop, cfg):
    """The park reason a loop has reached before its next round (max-total-rounds, then loop-usd), else None."""
    return ("max-total-rounds" if (loop["total_rounds"] or 0) >= int(cfg["loop.max_total_rounds"]) else
            "loop-usd" if loop_budget_hit(loop["usd"] or 0, cfg) else None)


def loop_spent(loop, cfg):
    """What a loop that loop_park_due parks has used, and its limits; for loop-usd also the command that raises the
    limit."""
    spent = (f"{loop['total_rounds'] or 0} rounds of loop.max_total_rounds {cfg['loop.max_total_rounds']},"
             f" ${loop['usd'] or 0:.2f} of budget.loop_usd {cfg['budget.loop_usd']}")
    if loop_park_due(loop, cfg) == "loop-usd":
        spent += f"; raise it with: ork loop resume L{loop['id']} --set budget.loop_usd=<n>"
    return spent
