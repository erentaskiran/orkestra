"""A stand-in for the Gitea REST API, enough for ork's tests. It runs in a thread of
the test process on 127.0.0.1; PRs live in memory, merges really happen in the bare
repo `origin`. Every request is recorded in `requests` as (method, path, auth, body).
Knobs: version_mode "gitea" (200 with a token, 401 JSON without) or "html" (not
Gitea); refuse_merge answers 405; hook(method, path) runs before each request is handled.
CI: statuses {sha: [{context, status}]} and reviews {pr number: [review]}; with auto_green
(the default) opening a PR posts a green CI status, a review-bot error and a review-bot
review for its head, like the real instance; GiteaGate turns it off and sets them itself.
Issues (ork's claims, design §10): issues {n: {title, body, labels, state, comments}}, labels {id: name},
private (the repo's visibility, False by default), refuse_issue_create answers 500 to every issue create."""
import json, re, subprocess, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer

TOKEN = "s3cret-token"


class FakeGitea:
    def __init__(self, origin, owner="o", name="r"):
        self.origin, self.prefix = origin, f"/api/v1/repos/{owner}/{name}"
        self.prs, self.requests = {}, []
        self.version_mode, self.refuse_merge, self.hook = "gitea", False, None
        self.statuses, self.reviews, self.auto_green = {}, {}, True
        self.issues, self.labels, self.private, self.refuse_issue_create = {}, {}, False, False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                auth = self.headers.get("Authorization")
                fake.requests.append((self.command, self.path, auth, body))
                if fake.hook:
                    fake.hook(self.command, self.path)
                status, out = fake.handle(self.command, self.path, auth, body)
                raw = out.encode() if isinstance(out, str) else json.dumps(out).encode() if out is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "text/html" if isinstance(out, str) else "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PATCH = _any

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def head_of(self, branch):
        return subprocess.run(["git", "--git-dir", self.origin, "rev-parse", f"refs/heads/{branch}"],
                              capture_output=True, text=True).stdout.strip()

    def view(self, n):
        pr = self.prs[n]
        return {"number": n, "state": pr["state"], "merged": pr["merged"],
                "merge_commit_sha": pr.get("merge_commit_sha"),
                "head": {"sha": pr.get("merged_head") or self.head_of(pr["head"]), "ref": pr["head"]},
                "base": {"ref": pr["base"]}}

    def merge(self, n):
        """Merge PR n into its base in the bare origin, like Gitea's merge button."""
        pr = self.prs[n]
        with tempfile.TemporaryDirectory() as d:
            run = lambda *a: subprocess.run(["git", "-C", d, "-c", "user.name=gitea", "-c", "user.email=g@x", *a],
                                            check=True, capture_output=True, text=True)
            subprocess.run(["git", "clone", "-q", self.origin, d], check=True, capture_output=True)
            run("checkout", "-q", pr["base"])
            run("merge", "--no-ff", "--no-edit", f"origin/{pr['head']}")
            run("push", "-q", "origin", pr["base"])
            pr["merge_commit_sha"] = run("rev-parse", "HEAD").stdout.strip()
        pr["merged_head"] = self.head_of(pr["head"])
        pr["state"], pr["merged"] = "closed", True

    @staticmethod
    def review(login, sha, body="### Code review\n\nLooks fine."):
        return {"user": {"login": login}, "state": "COMMENT", "body": body, "commit_id": sha,
                "stale": False, "official": False, "dismissed": False}

    def handle_issue(self, method, path, body):
        """Issues, their comments and labels; None for any other path."""
        if path == self.prefix + "/labels":
            if method == "GET":
                return 200, [{"id": i, "name": n} for i, n in self.labels.items()]
            if body.get("name") in self.labels.values():
                return 409, {"message": "label already exists"}
            i = len(self.labels) + 1
            self.labels[i] = body["name"]
            return 201, {"id": i, "name": body["name"]}
        if path == self.prefix + "/issues":
            if method == "GET":
                return 200, [{"number": n, "title": i["title"], "html_url": f"{self.url}/o/r/issues/{n}"}
                             for n, i in self.issues.items() if i["state"] == "open"]
            if self.refuse_issue_create:
                return 500, {"message": "internal error"}
            if any(x not in self.labels for x in body.get("labels") or ()):
                return 422, {"message": "label does not exist"}
            n = len(self.issues) + 1
            self.issues[n] = {"title": body["title"], "body": body["body"], "state": "open", "comments": [],
                              "labels": [self.labels[x] for x in body.get("labels") or ()]}
            return 201, {"number": n, "html_url": f"{self.url}/o/r/issues/{n}"}
        m = re.fullmatch(re.escape(self.prefix) + r"/issues/(\d+)/comments", path)
        if m and method == "POST" and int(m.group(1)) in self.issues:
            self.issues[int(m.group(1))]["comments"].append(body["body"])
            return 201, {"id": 1, "body": body["body"]}
        return None

    def handle(self, method, path, auth, body):
        if path == "/api/v1/version":
            if self.version_mode == "html":
                return 404, "<html>not found</html>"
            if auth != f"token {TOKEN}":
                return 401, {"message": "Only signed in user is allowed to call APIs."}
            return 200, {"version": "1.27.0"}
        if auth != f"token {TOKEN}":
            return 401, {"message": "token is required"}
        if method == "GET" and path == self.prefix:
            return 200, {"full_name": self.prefix.split("/repos/", 1)[-1], "permissions": {"push": True},
                         "private": self.private}
        issue = self.handle_issue(method, path.split("?", 1)[0], body)
        if issue is not None:
            return issue
        if method == "POST" and path == self.prefix + "/pulls":
            n = len(self.prs) + 1
            self.prs[n] = {"base": body["base"], "head": body["head"], "title": body["title"],
                           "state": "open", "merged": False}
            if self.auto_green:
                sha = self.head_of(body["head"])
                self.statuses[sha] = [{"context": "CI / test (pull_request)", "status": "success"},
                                      {"context": "review-bot", "status": "error"}]
                self.reviews[n] = [self.review("review-bot", sha)]
            return 201, self.view(n)
        m = re.fullmatch(re.escape(self.prefix) + r"/commits/([0-9a-f]+)/status", path)
        if m and method == "GET":
            sts = self.statuses.get(m.group(1), [])
            states = {s["status"] for s in sts}
            state = next((x for x in ("error", "failure", "pending") if x in states), "success" if sts else "pending")
            return 200, {"state": state, "statuses": sts}
        m = re.fullmatch(re.escape(self.prefix) + r"/pulls/(\d+)/reviews", path)
        if m and method == "GET" and int(m.group(1)) in self.prs:
            return 200, self.reviews.get(int(m.group(1)), [])
        m = re.fullmatch(re.escape(self.prefix) + r"/pulls/(\d+)(/merge)?", path)
        if not m or int(m.group(1)) not in self.prs:
            return 404, {"message": "not found"}
        n = int(m.group(1))
        if m.group(2) and method == "POST":
            if not isinstance(body, dict) or body.get("do") != "merge":
                return 422, {"message": "[Do]: Required"}
            if self.refuse_merge or self.prs[n]["state"] != "open":
                return 405, {"message": "Please try again later"}
            if body.get("head_commit_id") != self.head_of(self.prs[n]["head"]):
                return 409, {"message": "head out of date"}
            self.merge(n)
            return 200, None
        if method == "GET" and not m.group(2):
            return 200, self.view(n)
        if method == "PATCH" and not m.group(2):
            if body.get("state") == "closed" and not self.prs[n]["merged"]:
                self.prs[n]["state"] = "closed"
            return 201, self.view(n)
        return 405, {"message": "method not allowed"}
