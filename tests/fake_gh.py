#!/usr/bin/env python3
"""A stand-in for gh, enough for ork's tests. PRs (title, body) live in $FAKE_GH_STATE (json);
merges really happen in the bare repo $FAKE_ORIGIN. Without these variables they are gh.json and origin.git beside the
path this was started as, so a test links `gh` to this file in its directory.
A file `broken-<a>-<b>` there makes every `gh <a> <b>` print oops to stderr and exit 1. While a file `gh-calls` is there,
the argv of each call is added to it as a line of json.
FAKE_GH_REQUIRE_CHECKS=1 makes a plain merge fail and --auto only queue it.
`fake_gh.py complete <n>` finishes a queued auto-merge.
Knobs in the state file too (loop steps run with env -i): "require_checks" as above; "refuse": every
`pr merge` fails with that text; "merge_queue": every `pr merge` exits 0 and gives the PR that state, OPEN or CLOSED; "hang_after_merge": a merge is done, then gh hangs (killed by the test).
FAKE_GH_ON_MERGE: a shell command run by a `pr merge` that merges, before it does.
FAKE_GH_ON_CREATE: a shell command run by `pr create` before it answers. Like gh, `pr create` refuses a
second open PR for the same head branch.
`pr checks <n> --json ...` prints the PR's "checks" list, else the state file's "checks", else one passing check
named CI; an empty list answers like gh does with no checks ("no checks reported on the '<branch>' branch", exit 1).
Issues (ork's claims, design §10) live in the same state file: "issues" {n: {title, body, labels, state, comments}},
"labels" [name], "visibility" (PUBLIC by default); "refuse_issue_create": every `issue create` fails with that text; "refuse_fetch": every `repo view` and
`issue list` (a claim's fetch) fails with that text.
"push_base_on_checks": the first `pr checks` call adds an empty-change commit on the PR's base branch in the origin and clears the knob.
Every issue and label call is logged to "issue_log" as its argv.
`run rerun <id> [--failed]` appends [id, "--failed" in args] to "reruns"; "refuse_rerun" makes it print that text to
stderr and exit 1; otherwise, when "after_rerun" is a list, every open PR's "checks" becomes that list.
`run list --json databaseId` prints the "runs" of the state file, a list of {id, sha, branch, event} ([] by default),
filtered by --commit, --branch and --event and cut to --limit; "refuse_runs" makes it print that text to stderr and exit 1.
`pr list [--head <branch>] --json ...` prints the asked fields (number, baseRefName, body) of the PRs, of that branch
with --head, in --state (open by default, or all), cut to --limit (30 by default).
`issue view <n> --repo [github.com/]<o>/<r> --json ...` prints the asked fields; a PR number answers with a url that ends
in /pull/<n>, an unknown number fails. `api user` prints the login, the state file's "login" (default me).
`issue list` prints the asked fields of the issues, the newest first, filtered by --author (@me is the login), --state (open by
default, or all) and --label, and cut to --limit (30 by default). An issue may have "created" and "updated" (dates of GitHub).
An issue may have "author" and "url"; a comment is a string or {author, body}. Without an author both belong to the login.
`api graphql -F number=<n> -f query=...` answers who edited issue n. An issue may have "edits" (of its text) and "renames",
and a comment that is an object may have "edits": each a list of logins, null for a deleted account, none by default.
"edits_total" (issue or comment), "renames_total" and "comments_total" (issue) let GitHub count more than the answer holds.
A merge closes every issue that the PR's body names with a closing word and #<n>, as GitHub does.
`run view --job <id> --log-failed` prints "logs"[id] of the state file; without one it fails with "refuse_log", by
default "log not found".
`pr comment <n> --body <text>` appends the text to that PR's "comments".
"queue_entries": a `pr merge` puts the PR into the merge queue (its "queued") and exits with this number; for a queued PR
it does nothing and exits 0, as gh does also with --disable-auto. `api graphql -f id=PR_<n> -f query=...` answers what waits
on the PR ("queued", "auto"), takes it out of the queue or ends its auto-merge; "keep_entries": it says yes to both and does
nothing."""
import json, os, re, subprocess, sys, tempfile, time

HOME = os.path.dirname(os.path.abspath(sys.argv[0]))
STATE = os.environ.get("FAKE_GH_STATE", os.path.join(HOME, "gh.json"))
ORIGIN = os.environ.get("FAKE_ORIGIN", os.path.join(HOME, "origin.git"))


def load():
    return json.load(open(STATE)) if os.path.exists(STATE) else {"n": 0, "prs": {}}


def save(s):
    json.dump(s, open(STATE, "w"))


def head_of(branch):
    return subprocess.run(["git", "--git-dir", ORIGIN, "rev-parse", f"refs/heads/{branch}"],
                          capture_output=True, text=True).stdout.strip()


def do_merge(pr, squash):
    with tempfile.TemporaryDirectory() as d:
        run = lambda *a: subprocess.run(["git", "-C", d, "-c", "user.name=gh", "-c", "user.email=gh@x", *a],
                                        check=True, capture_output=True, text=True)
        subprocess.run(["git", "clone", "-q", ORIGIN, d], check=True, capture_output=True)
        run("checkout", "-q", pr["base"])
        if squash:
            run("merge", "--squash", f"origin/{pr['head']}")
            run("commit", "-qm", f"squash {pr['head']}")
        else:
            run("merge", "--no-ff", "--no-edit", f"origin/{pr['head']}")
        run("push", "-q", "origin", pr["base"])
        pr["mergeCommit"] = run("rev-parse", "HEAD").stdout.strip()
    pr["headRefOid"] = head_of(pr["head"])
    pr["state"] = "MERGED"


def opt(args, name):
    return args[args.index(name) + 1] if name in args else None


def close_issues(s, pr):
    for n in re.findall(r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?):?\s+#(\d+)", pr.get("body") or "", re.I):
        if n in s.get("issues", {}):
            s["issues"][n]["state"] = "CLOSED"


def asked(args, row):
    return {key: row[key] for key in opt(args, "--json").split(",")}


def view_issue(s, a):
    n, me = a[2], s.get("login", "me")
    name = (opt(a, "--repo") or "o/r").removeprefix("github.com/")
    if n in s["prs"]:
        pr, kind = s["prs"][n], "pull"
    elif n in s.get("issues", {}):
        pr, kind = s["issues"][n], "issues"
    else:
        print(f"GraphQL: Could not resolve to an issue or pull request with the number of {n}. (repository.issue)",
              file=sys.stderr)
        return 1
    comments = [c if isinstance(c, dict) else {"author": me, "body": c} for c in pr.get("comments", [])]
    row = {"number": int(n), "title": pr.get("title") or "", "body": pr.get("body") or "", "state": pr["state"],
           "url": pr.get("url", f"https://github.com/{name}/{kind}/{n}"), "author": {"login": pr.get("author", me)},
           "comments": [{"author": {"login": c["author"]}, "body": c["body"],
                         "createdAt": f"2026-01-01T00:00:{k:02d}Z"} for k, c in enumerate(comments)]}
    print(json.dumps(asked(a, row)))
    return 0


def list_issues(s, a):
    me, author, state, label = s.get("login", "me"), opt(a, "--author"), opt(a, "--state") or "open", opt(a, "--label")
    name = (opt(a, "--repo") or "o/r").removeprefix("github.com/")
    rows = []
    for n, i in s.get("issues", {}).items():
        labels, created = i.get("labels", []), i.get("created", "2026-01-01T00:00:00Z")
        if author not in (None, i.get("author", me)) and not (author == "@me" and i.get("author", me) == me):
            continue
        if state not in ("all", i["state"].lower()) or label not in (None, *labels):
            continue
        rows.append({"number": int(n), "title": i["title"], "url": i.get("url", f"https://github.com/{name}/issues/{n}"),
                     "createdAt": created, "updatedAt": i.get("updated", created), "labels": [{"name": x} for x in labels]})
    rows.sort(key=lambda row: (row["createdAt"], row["number"]), reverse=True)
    print(json.dumps([asked(a, row) for row in rows[:int(opt(a, "--limit") or 30)]]))
    return 0


def account(login):
    return None if login is None else {"login": login}


def connection(row, key, nodes):
    return {"totalCount": row.get(f"{key}_total", len(nodes)), "nodes": nodes}


def edits_of(row):
    return connection(row, "edits", [{"editor": account(x)} for x in row.get("edits", [])])


def issue_edits(s, n):
    issue, me = s["issues"][n], s.get("login", "me")
    comments = [c if isinstance(c, dict) else {"author": me} for c in issue.get("comments", [])]
    renames = issue.get("renames", [])
    found = {"userContentEdits": edits_of(issue),
             "timelineItems": {"pageInfo": {"hasNextPage": issue.get("renames_total", len(renames)) > len(renames)},
                               "nodes": [{"actor": account(x)} for x in renames]},
             "comments": connection(issue, "comments", [{"author": account(c["author"]), "userContentEdits": edits_of(c)}
                                                        for c in comments])}
    print(json.dumps({"data": {"repository": {"issue": found}}}))
    return 0


def graphql(s, a):
    fields = dict(a[i + 1].split("=", 1) for i, x in enumerate(a) if x in ("-f", "-F"))
    if "number" in fields:
        return issue_edits(s, fields["number"])
    pr, query = s["prs"][fields["id"].removeprefix("PR_")], fields["query"]
    for name, key in (("dequeuePullRequest", "queued"), ("disablePullRequestAutoMerge", "auto")):
        if name in query:
            if not pr.get(key):
                print(f"gh: {name}: nothing to end", file=sys.stderr)
                return 1
            pr[key] = bool(s.get("keep_entries"))
            save(s)
            print(json.dumps({"data": {name: {"clientMutationId": None}}}))
            return 0
    print(json.dumps({"data": {"node": {"state": pr["state"], "isInMergeQueue": bool(pr.get("queued")),
                                        "autoMergeRequest": {"enabledAt": "now"} if pr.get("auto") else None}}}))
    return 0


def main(a):
    if os.path.exists(os.path.join(HOME, "gh-calls")):
        with open(os.path.join(HOME, "gh-calls"), "a") as f:
            f.write(json.dumps(a) + "\n")
    if os.path.exists(os.path.join(HOME, "broken-" + "-".join(a[:2]))):
        print("oops", file=sys.stderr)
        return 1
    s = load()
    if a[:2] == ["auth", "status"]:
        return 0
    if a[0] == "complete":
        pr = s["prs"][a[1]]
        do_merge(pr, pr.get("squash"))
        close_issues(s, pr)
        save(s)
        return 0
    if a[:2] == ["pr", "create"]:
        dup = [n for n, pr in s["prs"].items() if pr["head"] == opt(a, "--head") and pr["state"] == "OPEN"]
        if dup:
            print(f"a pull request for branch \"{opt(a, '--head')}\" into branch \"{opt(a, '--base')}\" already "
                  f"exists:\nhttps://github.com/o/r/pull/{dup[0]}", file=sys.stderr)
            return 1
        if os.environ.get("FAKE_GH_ON_CREATE"):
            subprocess.run(os.environ["FAKE_GH_ON_CREATE"], shell=True, check=True)
        s["n"] += 1
        s["prs"][str(s["n"])] = {"base": opt(a, "--base"), "head": opt(a, "--head"), "state": "OPEN",
                                 "title": opt(a, "--title"), "body": opt(a, "--body")}
        save(s)
        print(f"https://github.com/o/r/pull/{s['n']}")
        return 0
    if a[:2] == ["pr", "merge"]:
        pr = s["prs"][a[2]]
        if pr.get("queued"):
            print(f"! Pull request #{a[2]} is already queued to merge", file=sys.stderr)
            return 0
        if head_of(pr["head"]) != opt(a, "--match-head-commit"):
            print("head does not match", file=sys.stderr)
            return 1
        squash = "--squash" in a
        if s.get("queue_entries") is not None:
            pr["queued"] = True
            save(s)
            return s["queue_entries"]
        if s.get("merge_queue"):
            pr["state"] = s["merge_queue"]
            save(s)
            print("! The merge strategy for main is set by the merge queue", file=sys.stderr)
            return 0
        if s.get("refuse"):
            print(s["refuse"], file=sys.stderr)
            return 1
        if os.environ.get("FAKE_GH_REQUIRE_CHECKS") or s.get("require_checks"):
            if "--auto" not in a:
                pr["squash"] = squash
                save(s)
                print("required status checks pending\nTo have it merged later, add the `--auto` flag.\n"
                      "To merge it now, add the `--admin` flag.", file=sys.stderr)
                return 1
            pr["auto"], pr["squash"] = True, squash
            save(s)
            return 0
        if os.environ.get("FAKE_GH_ON_MERGE"):
            subprocess.run(os.environ["FAKE_GH_ON_MERGE"], shell=True, check=True)
        do_merge(pr, squash)
        close_issues(s, pr)
        save(s)
        if s.get("hang_after_merge"):
            time.sleep(600)
        return 0
    if a[:2] == ["pr", "view"]:
        pr = s["prs"][a[2]]
        if opt(a, "--json") == "id":
            print(json.dumps({"id": f"PR_{a[2]}"}))
            return 0
        print(json.dumps({"state": pr["state"], "headRefOid": pr.get("headRefOid") or head_of(pr["head"]),
                          "baseRefName": pr.get("base"),
                          "mergeCommit": {"oid": pr.get("mergeCommit", "")} if pr.get("mergeCommit") else None}))
        return 0
    if a[:2] == ["pr", "list"]:
        head, state = opt(a, "--head"), opt(a, "--state") or "open"
        found = [asked(a, {"number": int(n), "baseRefName": pr.get("base"), "body": pr.get("body") or ""})
                 for n, pr in s["prs"].items()
                 if head in (None, pr.get("head")) and state in ("all", pr["state"].lower())]
        print(json.dumps(found[:int(opt(a, "--limit") or 30)]))
        return 0
    if a[:2] == ["pr", "checks"]:
        pr = s["prs"][a[2]]
        if s.get("push_base_on_checks"):
            git = lambda *g: subprocess.run(["git", "--git-dir", ORIGIN, *g], check=True, capture_output=True,
                                            text=True).stdout.strip()
            tip = head_of(pr["base"])
            new = git("-c", "user.name=gh", "-c", "user.email=gh@x", "commit-tree", f"{tip}^{{tree}}", "-p", tip,
                      "-m", "base moved")
            git("update-ref", f"refs/heads/{pr['base']}", new)
            s["push_base_on_checks"] = False
            save(s)
        checks = pr.get("checks", s.get("checks", [{"name": "CI", "state": "SUCCESS", "bucket": "pass"}]))
        if not checks:
            print(f"no checks reported on the '{pr['head']}' branch", file=sys.stderr)
            return 1
        print(json.dumps(checks))
        return 0
    if a[:2] == ["run", "rerun"]:
        s.setdefault("reruns", []).append([a[2], "--failed" in a])
        if s.get("refuse_rerun"):
            print(s["refuse_rerun"], file=sys.stderr)
            save(s)
            return 1
        if isinstance(s.get("after_rerun"), list):
            for pr in s["prs"].values():
                if pr["state"] == "OPEN":
                    pr["checks"] = s["after_rerun"]
        save(s)
        return 0
    if a[:2] == ["run", "view"] and "--log-failed" in a:
        log = s.get("logs", {}).get(opt(a, "--job"))
        if log is None:
            print(s.get("refuse_log", "log not found"), file=sys.stderr)
            return 1
        print(log)
        return 0
    if a[:2] == ["run", "list"]:
        if s.get("refuse_runs"):
            print(s["refuse_runs"], file=sys.stderr)
            return 1
        want = [(key, opt(a, name)) for key, name in (("sha", "--commit"), ("branch", "--branch"), ("event", "--event"))]
        found = [r for r in s.get("runs", []) if all(v is None or r.get(key) == v for key, v in want)]
        print(json.dumps([{"databaseId": r["id"]} for r in found[:int(opt(a, "--limit") or 20)]]))
        return 0
    if a[:2] == ["pr", "comment"]:
        s["prs"][a[2]].setdefault("comments", []).append(opt(a, "--body"))
        save(s)
        return 0
    if a[:2] == ["pr", "close"]:
        s["prs"][a[2]]["state"] = "CLOSED"
        save(s)
        return 0
    if a[0] in ("issue", "label", "repo"):
        s.setdefault("issue_log", []).append(a)
        save(s)
    if a[:2] in (["repo", "view"], ["issue", "list"]) and s.get("refuse_fetch"):
        print(s["refuse_fetch"], file=sys.stderr)
        return 1
    if a[:2] == ["api", "graphql"]:
        return graphql(s, a)
    if a[:2] == ["api", "user"]:
        print(json.dumps({"login": s.get("login", "me")}))
        return 0
    if a[:2] == ["issue", "view"]:
        return view_issue(s, a)
    if a[:2] == ["repo", "view"]:
        print(json.dumps({"visibility": s.get("visibility", "PUBLIC")}))
        return 0
    if a[:2] == ["label", "list"]:
        print(json.dumps([{"name": n} for n in s.get("labels", [])]))
        return 0
    if a[:2] == ["label", "create"]:
        if a[2] in s.get("labels", []):
            print(f"label with name \"{a[2]}\" already exists", file=sys.stderr)
            return 1
        s.setdefault("labels", []).append(a[2])
        save(s)
        return 0
    if a[:2] == ["issue", "list"]:
        return list_issues(s, a)
    if a[:2] == ["issue", "create"]:
        if s.get("refuse_issue_create"):
            print(s["refuse_issue_create"], file=sys.stderr)
            return 1
        label = opt(a, "--label")
        if label and label not in s.get("labels", []):
            print(f"could not add label: '{label}' not found", file=sys.stderr)
            return 1
        s["n"] += 1
        s.setdefault("issues", {})[str(s["n"])] = {"title": opt(a, "--title"), "body": opt(a, "--body"),
                                                   "labels": [label] if label else [], "state": "OPEN",
                                                   "comments": [], "repo": opt(a, "--repo")}
        save(s)
        print(f"https://github.com/o/r/issues/{s['n']}")
        return 0
    if a[:2] == ["issue", "comment"]:
        s["issues"][a[2]]["comments"].append(opt(a, "--body"))
        save(s)
        print(f"https://github.com/o/r/issues/{a[2]}#issuecomment-1")
        return 0
    print("fake gh: unknown " + " ".join(a), file=sys.stderr)
    return 2


sys.exit(main(sys.argv[1:]))
