"""Claims (design §10, requirements I1-I7): the claim state machine, admission against the claim
budget and depth, redaction before any forge write, duplicate matching, and the request payloads ork
sends to GitHub (gh arguments) and Gitea (method, path, body). Pure functions, standard library only:
no network, no ork.db."""
import re


STATES = ("proposed", "verifying", "confirmed", "held", "confirmed-pending", "rejected", "duplicate",
          "filed", "over-budget", "refused", "approved", "staged-self")
EVENTS = ("verified-confirmed", "verified-rejected", "verified-duplicate", "loop-ended", "approve",
          "refuse", "filed", "over-budget", "refused-self", "duplicate-found", "self-repo-unset")
LABEL = "ork-found"
CLAIM_GONE = "not admitted: ork refused the contract that made it"
STOPWORDS = frozenset("a an and are as at be by for from in is it its no not of on or that the this to when while with".split())
SELF_JACCARD, SELF_LOOPS = 0.2, 3
EDGES = {
    ("proposed", "over-budget"): ("over-budget",),
    ("proposed", "refused-self"): ("refused",),
    ("proposed", "self-repo-unset"): ("staged-self",),
    ("staged-self", "refuse"): ("refused",),
    ("proposed", "refuse"): ("refused",),
    ("proposed", "approve"): ("approved", "proposed"),
    ("proposed", "verified-rejected"): ("rejected",),
    ("proposed", "verified-confirmed"): ("held", "confirmed-pending", "confirmed"),
    ("proposed", "verified-duplicate"): ("held", "confirmed-pending", "duplicate"),
    ("verifying", "verified-rejected"): ("rejected",),
    ("verifying", "verified-confirmed"): ("held", "confirmed-pending", "confirmed"),
    ("verifying", "verified-duplicate"): ("held", "confirmed-pending", "duplicate"),
    ("held", "loop-ended"): ("confirmed-pending", "confirmed", "duplicate"),
    ("confirmed-pending", "approve"): ("approved",),
    ("confirmed-pending", "refuse"): ("refused",),
    ("confirmed", "filed"): ("filed", "duplicate"),
    ("duplicate", "filed"): ("duplicate", "filed"),
    ("approved", "filed"): ("filed", "duplicate"),
    ("approved", "duplicate-found"): ("confirmed-pending",),
}


def _after_verdict(verdict, ctx):
    """Where a confirmed or duplicate claim goes once ork may act on it (loop ended): public targets wait
    for approval (I7), private ones are ready to post."""
    if ctx.get("needs_approval", True):
        return "confirmed-pending"
    return "duplicate" if verdict == "duplicate" else "confirmed"


def claim_next(state, event, ctx):
    """The state after `event`. Raises ValueError, naming both, for an unknown state or event or an
    edge design §10 does not draw.

    ctx keys (all optional; missing ones fail closed):
      kind            "issue" | "task" (default "issue")
      loop_running    the claim's loop is not yet done, parked or cancelled (default True: hold)
      needs_approval  needs_approval() of the target (default True)
      verdict         the claim-verify verdict, "confirmed" | "duplicate" (for loop-ended); for filed, what
                      the post step did: "duplicate" (commented on an open issue) or "confirmed" (created one);
                      a duplicate claim defaults to "duplicate", any other to "confirmed"
      brief_ok        the task has a brief with EDIT/CREATE lines and an ACCEPT (approve of a task)
      auto, template  approval by a loop.auto_approve rule, and the brief template it names
      auto_today, max_auto   auto approvals today and loop.max_auto_tasks_per_day"""
    if state not in STATES or event not in EVENTS or (state, event) not in EDGES:
        raise ValueError(f"claim: no edge from {state!r} on {event!r}")
    kind = ctx.get("kind", "issue")
    if event in ("verified-confirmed", "verified-rejected", "verified-duplicate", "filed",
                 "duplicate-found") and kind != "issue":
        raise ValueError(f"claim: no edge from {state!r} on {event!r} for a {kind} claim")
    if event == "verified-rejected":
        return "rejected"
    if event in ("verified-confirmed", "verified-duplicate"):
        verdict = event.split("-", 1)[1]
        return "held" if ctx.get("loop_running", True) else _after_verdict(verdict, ctx)
    if event == "loop-ended":
        verdict = ctx.get("verdict")
        if verdict not in ("confirmed", "duplicate"):
            raise ValueError(f"claim: {state!r} on {event!r} needs verdict confirmed or duplicate, got {verdict!r}")
        return _after_verdict(verdict, ctx)
    if event == "approve" and state == "proposed":
        if kind != "task":
            raise ValueError(f"claim: no edge from {state!r} on {event!r} for a {kind} claim")
        if ctx.get("auto"):
            if not ctx.get("template"):
                raise ValueError(f"claim: {state!r} on {event!r} by loop.auto_approve needs a rule naming a brief template")
            today, cap = ctx.get("auto_today"), ctx.get("max_auto")
            if today is None or cap is None or today >= cap:
                return "proposed"
        elif not ctx.get("brief_ok"):
            raise ValueError(f"claim: {state!r} on {event!r} needs a brief with EDIT/CREATE lines and an ACCEPT")
        return "approved"
    if event == "filed":
        verdict = ctx.get("verdict", "duplicate" if state == "duplicate" else "confirmed")
        return "duplicate" if verdict == "duplicate" else "filed"
    return EDGES[(state, event)][0]


def admit_claims(claims, *, budget, depth, max_depth, self_repo):
    """[(claim, state)] in input order for the claims of one result (I1, I6). `budget` is the number of
    claims the loop may still verify, `depth` the depth of claims from this loop, `max_depth` is
    loop.claim_depth. Refused claims (depth above max_depth) and staged-self claims (target orkestra
    without self_repo) do not use budget; past the budget the rest are over-budget."""
    out, left = [], budget
    for c in claims:
        if depth > max_depth:
            out.append((c, claim_next("proposed", "refused-self", {})))
        elif c.get("target") == "orkestra" and not self_repo:
            out.append((c, claim_next("proposed", "self-repo-unset", {})))
        elif left <= 0:
            out.append((c, claim_next("proposed", "over-budget", {})))
        else:
            left -= 1
            out.append((c, "proposed"))
    return out


def needs_approval(target_visibility, source_visibility):
    """True unless the target repo is private (I7): gh reports PUBLIC/PRIVATE/INTERNAL, Gitea a private
    bool the caller maps to "private". An unknown target visibility needs approval. The source's
    visibility does not change the answer: a public target always waits, a private one never does."""
    return str(target_visibility or "").strip().lower() != "private"


SECRET_RES = [
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"(?:[A-Za-z0-9+/=]{1,80}\s+){0,3}-----END [A-Z ]*PRIVATE KEY-----"),
]
KEYED_SECRET_RES = [
    re.compile(r"(?i)(\bauthorization:\s*(?:token|bearer|basic)\s+)\S+"),
    re.compile(r"(\b[A-Z][A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|API_KEY)[A-Z0-9_]*=)\S+"),
    re.compile(r"(://)[^/\s]+(?=@)"),
]
PATH_TAIL = r"""[^\s'"`<>()\[\]{},;]*"""
HOME_PATH_RE = re.compile(r"/home/[^/\s'\"`<>()\[\]{},;]+(?:/" + PATH_TAIL + r")?|(?<![\w.~/-])~/" + PATH_TAIL)
MIN_NOTE = 12


def _norm(line):
    return " ".join(line.split()).casefold()


def hide_tokens(text):
    """text without token-shaped strings and the credentials of a URL."""
    for rx in SECRET_RES:
        text = rx.sub("[redacted]", text)
    for rx in KEYED_SECRET_RES:
        text = rx.sub(r"\1[redacted]", text)
    return text


def redact(text, *, home, memory_root, secrets, user_note_lines, paths=()):
    """`text` with what I7 keeps off a forge removed: any line containing a normalized user-note line of
    at least 12 characters, the given secret values (token file value, forge tokens), the memory root,
    absolute home paths (`home`, /home/<user>/..., ~/...), the absolute `paths` (STATE, HIDDEN, wherever they
    lie) and token-shaped strings."""
    notes = [n for n in (_norm(x) for x in user_note_lines) if len(n) >= MIN_NOTE]
    lines = text.split("\n")
    for i, line in enumerate(lines):
        n = _norm(line)
        if any(x in n for x in notes):
            lines[i] = "[redacted line]"
    text = "\n".join(lines)
    for s in sorted((s for s in secrets if s and s.strip()), key=len, reverse=True):
        text = text.replace(s.strip(), "[redacted]")
    text = hide_tokens(text)
    roots = [(memory_root, "<memory>")] + [(p, "<path>") for p in sorted(paths, key=len, reverse=True)]
    for root, mark in roots + [(home, "<path>")]:
        root = (root or "").rstrip("/")
        if root:
            text = re.sub(re.escape(root) + r"(?![^/\s'\"`<>()\[\]{},;])(?:/" + PATH_TAIL + ")?", mark, text)
    return HOME_PATH_RE.sub("<path>", text)


def _title_words(title):
    return frozenset(re.findall(r"[a-z0-9]+", (title or "").casefold()))


def title_jaccard(a, b):
    """Jaccard similarity of the titles' words without STOPWORDS; 0.0 when either has no words left."""
    wa, wb = _title_words(a) - STOPWORDS, _title_words(b) - STOPWORDS
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def find_duplicate(title, open_issues):
    """Number of the first open issue whose title has the same normalized words as `title` (I3; case,
    punctuation and word order ignored), None when there is none or `title` has no words.
    `open_issues` are dicts with `number` and `title`, as gh and Gitea list them."""
    words = _title_words(title)
    if not words:
        return None
    for issue in open_issues:
        if _title_words(issue.get("title")) == words:
            return int(issue["number"])
    return None


def gh_issue_create_argv(repo, title, body, label=LABEL):
    """Arguments for ork's gh() (which prepends the gh binary) to file an issue on `repo` (owner/name)."""
    return ["issue", "create", "--repo", repo, "--title", title, "--body", body, "--label", label]


def gh_issue_comment_argv(repo, number, body):
    """Arguments for ork's gh() to comment on issue `number` of `repo` (owner/name)."""
    return ["issue", "comment", str(int(number)), "--repo", repo, "--body", body]


def gitea_issue_create(owner, repo, title, body, label_ids):
    """(method, repo-relative path, JSON body) for ork's Gitea.call, which already prefixes the owner and repo;
    files an issue on Gitea; labels are label ids."""
    return ("POST", "/issues",
            {"title": title, "body": body, "labels": [int(x) for x in label_ids]})


def gitea_issue_comment(owner, repo, number, body):
    """(method, repo-relative path, JSON body) for ork's Gitea.call that comments on Gitea issue `number`."""
    return ("POST", f"/issues/{int(number)}/comments", {"body": body})
