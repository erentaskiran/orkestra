#!/usr/bin/env python3
"""A stand-in for gh, enough for ork's tests. PRs live in $FAKE_GH_STATE (json);
merges really happen in the bare repo $FAKE_ORIGIN.
FAKE_GH_REQUIRE_CHECKS=1 makes a plain merge fail and --auto only queue it.
`fake_gh.py complete <n>` finishes a queued auto-merge."""
import json, os, subprocess, sys, tempfile

STATE = os.environ["FAKE_GH_STATE"]
ORIGIN = os.environ["FAKE_ORIGIN"]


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


def main(a):
    s = load()
    if a[:2] == ["auth", "status"]:
        return 0
    if a[0] == "complete":
        pr = s["prs"][a[1]]
        do_merge(pr, pr.get("squash"))
        save(s)
        return 0
    if a[:2] == ["pr", "create"]:
        s["n"] += 1
        s["prs"][str(s["n"])] = {"base": opt(a, "--base"), "head": opt(a, "--head"), "state": "OPEN",
                                 "title": opt(a, "--title")}
        save(s)
        print(f"https://github.com/o/r/pull/{s['n']}")
        return 0
    if a[:2] == ["pr", "merge"]:
        pr = s["prs"][a[2]]
        if head_of(pr["head"]) != opt(a, "--match-head-commit"):
            print("head does not match", file=sys.stderr)
            return 1
        squash = "--squash" in a
        if os.environ.get("FAKE_GH_REQUIRE_CHECKS"):
            if "--auto" not in a:
                print("required status checks pending", file=sys.stderr)
                return 1
            pr["auto"], pr["squash"] = True, squash
            save(s)
            return 0
        do_merge(pr, squash)
        save(s)
        return 0
    if a[:2] == ["pr", "view"]:
        pr = s["prs"][a[2]]
        print(json.dumps({"state": pr["state"], "headRefOid": pr.get("headRefOid") or head_of(pr["head"]),
                          "mergeCommit": {"oid": pr.get("mergeCommit", "")} if pr.get("mergeCommit") else None}))
        return 0
    if a[:2] == ["pr", "close"]:
        s["prs"][a[2]]["state"] = "CLOSED"
        save(s)
        return 0
    print("fake gh: unknown " + " ".join(a), file=sys.stderr)
    return 2


sys.exit(main(sys.argv[1:]))
