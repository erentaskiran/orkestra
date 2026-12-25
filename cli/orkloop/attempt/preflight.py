"""Ork preflight: identity, access, SETUP and SUITE on the base before a job's first attempt."""
from ..forge import gitea, pull
from ..state import core, schema
from .prepare import in_fresh_worktree, path_problems, run_setup
from .tree import base_ref
from ..state.briefs import brief_paths
from ..state.config import loop_config
from ..state.core import Failed, Refused, Usage, get_job, git, record_check, sh, tail


def report(problems, warnings, ok_line, fail_line):
    for w in warnings:
        print(f"warning: {w}")
    if problems:
        raise Failed(fail_line + "\n- " + "\n- ".join(problems))
    print(ok_line)


def cmd_preflight(a):
    """Before a job's first attempt: is the plan written against the world as it is?
    Fetches origin, shows how far the base moved since the plan was made (and which of
    those commits touch the tasks' paths), checks git identity and landing access, and
    runs SETUP and the suite on the newest base in a throwaway worktree."""
    c = schema.db()
    job = get_job(c, a.job)
    if not job["repo"]:
        raise Usage(f"{a.job} has no repo (ork plan-set {a.job} --repo ...)")
    repo, problems, warnings, info = job["repo"], [], [], []
    if job["landing"] == "local" and git(repo, "rev-parse", "--is-bare-repository", check=False) == "true":
        problems.append(f"{repo} is a bare repository and landing local merges into a checkout: give --repo a checkout, "
                        "or another --landing")
    has_origin = sh(["git", "-C", repo, "remote", "get-url", "origin"], check=False)[0] == 0
    if has_origin:
        code, out = sh(["git", "-C", repo, "fetch", "-q", "origin"], check=False, limit=core.REMOTE_LIMIT_S)
        if code:
            problems.append("git fetch origin failed: " + tail(out, 3))
    if job["landing"] in ("pr", "gitea") or has_origin:
        local = git(repo, "rev-parse", "-q", "--verify", f"refs/heads/{job['base']}", check=False)
        remote = git(repo, "rev-parse", "-q", "--verify", f"refs/remotes/origin/{job['base']}", check=False)
        if local and remote and local != remote:
            behind = git(repo, "rev-list", "--count", f"{local}..{remote}", check=False) or "0"
            ahead = git(repo, "rev-list", "--count", f"{remote}..{local}", check=False) or "0"
            if behind != "0":
                warnings.append(f"local {job['base']} is {behind} commits behind origin/{job['base']} (ahead {ahead}): "
                                "plans and briefs written against the local checkout may be stale")
    base = git(repo, "rev-parse", "-q", "--verify", base_ref(job), check=False)
    if not base:
        problems.append(f"base {base_ref(job)} does not exist")
    else:
        since = job["created"]
        paths = []
        for t in c.execute("SELECT brief_text FROM tasks WHERE job=? AND state != 'cancelled'", (a.job,)):
            paths += [(":(glob)" + p) if any(ch in p for ch in "*?[") else p for p in brief_paths(t["brief_text"] or "")]
        moved = git(repo, "log", "--format=%h %ad %s", "--date=format:%Y-%m-%d %H:%M",
                    f"--since={since}", base, check=False).splitlines() if since else []
        if moved:
            info.append(f"{len(moved)} commits on {base_ref(job)} since the plan was made ({since}); newest: "
                        + "; ".join(moved[:5]))
            if paths:
                touching = git(repo, "log", "--format=%h %s", f"--since={since}", base, "--", *sorted(set(paths)),
                               check=False).splitlines()
                if touching:
                    warnings.append(f"{len(touching)} of them touch task paths (re-read the briefs): "
                                    + "; ".join(touching[:10]))
    for key in ("user.name", "user.email"):
        if not git(repo, "config", key, check=False):
            problems.append(f"git {key} is not set for {repo}: commits by workers and ork will fail")
    if job["landing"] == "gitea":
        try:
            st, _ = gitea.Gitea(repo).call("GET", "")
            if st != 200:
                problems.append(f"Gitea API answered HTTP {st} for the repository")
        except (Usage, Refused, Failed) as e:
            problems.append(f"Gitea access: {e}")
    elif job["landing"] == "pr":
        code, out = pull.gh("auth", "status", check=False)
        if code:
            why = f" ({out})" if code == core.NO_ANSWER else ""
            problems.append(f"gh auth status fails: PR landing needs it{why}")
    if base and not problems and not a.no_run:
        def go(wt):
            err = run_setup(job, wt)
            if err:
                return [err]
            if job["suite"]:
                code, out = sh(job["suite"], cwd=wt, check=False)
                if code:
                    return [f"the suite fails on the base {base[:12]} before any change:\n$ {job['suite']}\n{tail(out)}"]
                if git(wt, "status", "--porcelain"):
                    return ["SETUP or the suite leave files behind on the base (add them to .gitignore, or "
                            "every verify fails):\n" + git(wt, "status", "--porcelain")]
            return []
        problems += in_fresh_worktree(job, base, go)
    warnings += path_problems({"SUITE": job["suite"]}, loop_config(c, a.job, None)["loop.step_path"][0])
    for line in info:
        print(line)
    with core.locked():
        c = schema.db()
        record_check(c, a.job, None, "preflight", base or "", not problems and not a.no_run,
                     "; ".join(p.splitlines()[0] for p in problems) or f"base {base[:12]}")
        c.commit()
    report(problems, warnings, f"PREFLIGHT OK {a.job} | base {base_ref(job)} at {base[:12]}"
           + (" | setup and suite not run (--no-run): this does not unlock attempt-new" if a.no_run
              else " | setup and suite pass"),
           "PREFLIGHT FAILED")


def args_preflight(s):
    x = s.add_parser("preflight", help="before a job's first attempt: origin moved?, identity, access, setup+suite on base")
    x.add_argument("job"); x.add_argument("--no-run", action="store_true", help="skip running setup and the suite")
    x.set_defaults(f=cmd_preflight)
