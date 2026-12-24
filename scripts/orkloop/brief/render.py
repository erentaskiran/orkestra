"""The result of a `brief` round: the rules beyond its schema, and the brief text that ork writes from it."""
import posixpath
import re
import unicodedata

from ..round import prompt


NEEDED = {"done": ("problem", "evidence", "requirements", "tests", "accept", "may_change", "upkeep"),
          "question": ("questions",), "no": ("reason", "evidence")}
PATH_FIELDS = ("tests", "may_change", "must_not_change")
MAX_TEXT = 700
MAX_EVIDENCE = 2000
MAX_QUESTIONS = 3
UNPRINTABLE = ("Cc", "Cs", "Zl", "Zp")
FENCES = ("```", "~~~")
DIFF_HEAD = re.compile(r"\s*(?:diff --git |--- a/|\+\+\+ b/|@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@)")


def _text_problem(text, most):
    if any(unicodedata.category(ch) in UNPRINTABLE for ch in text):
        return "must be one line without control characters"
    if len(text) > most:
        return f"is longer than {most} characters"
    if any(f in text for f in FENCES) or DIFF_HEAD.match(text):
        return "holds a code fence or the head of a diff: a brief says what must be true, not how"
    return None


def _path_problem(entry, one_file):
    parts = [p for p in entry.split("/") if p not in ("", ".")]
    if entry != entry.strip() or entry == "none":
        return "is not a path: no outer spaces, and not the word `none`"
    if any(ch in entry for ch in ",:`"):
        return "must not hold a comma, a colon or a backtick"
    if all(set(p) <= {"*"} for p in parts):
        return "means the whole repository"
    if entry.startswith("/") or ".." in parts:
        return "must be a path below the top of the repository: not absolute and without `..`"
    if one_file and (entry.endswith(("/", "/.")) or any(ch in entry for ch in "*?[")):
        return "must be one file, not a folder or a glob"
    return None


def result_errors(result):
    """The errors of a brief result, schema errors included; an empty list means valid. Never raises for a result of
    a wrong type."""
    errs = prompt.schema_errors(prompt.load_schema("brief"), result)
    if not isinstance(result, dict):
        return errs
    status = result.get("status")
    for key in NEEDED.get(status, ()) if isinstance(status, str) else ():
        value = result.get(key)
        if key not in result:
            errs.append(f"$: status {status!r} needs the field {key!r}")
        elif value == [] or (isinstance(value, str) and not value.strip()):
            errs.append(f"$: status {status!r} needs the field {key!r}, which is empty")
    asked = result.get("questions")
    if status == "question" and isinstance(asked, list) and len(asked) > MAX_QUESTIONS:
        errs.append(f"$.questions: has {len(asked)} questions, at most {MAX_QUESTIONS} are allowed")
    for path, text in prompt._strings({k: v for k, v in result.items() if k != "claims"}):
        problem = _text_problem(text, MAX_EVIDENCE if path == "$.evidence" else MAX_TEXT)
        if problem:
            errs.append(f"{path}: {problem}")
    for key in PATH_FIELDS:
        entries = result.get(key)
        for i, entry in enumerate(entries if isinstance(entries, list) else ()):
            problem = _path_problem(entry, key == "tests") if isinstance(entry, str) else None
            if problem:
                errs.append(f"$.{key}[{i}]: {prompt._show(entry)} {problem}")
    return errs


def _one_line(text):
    return "".join(" " if unicodedata.category(ch) in UNPRINTABLE else ch for ch in text)


def _list(head, items):
    return [f"{head}:", *(f"- {x}" for x in items)] if items else []


def _as_git(entry):
    """entry in the form that briefs.in_scope matches with a path from git, with the same meaning."""
    out = "/".join(p for p in entry.split("/") if p not in ("", "."))
    if entry.endswith(("/", "/.")):
        out += "/"
    top_only = "/" in entry and "/" not in out and any(ch in out for ch in "*?[")
    return f"/{out}" if top_only else out


def brief_text(result, title, tests, exists):
    """The brief of a `done` result that result_errors accepts. tests are the committed test paths, exists(path) says
    whether the base has a path."""
    fixed = {posixpath.normpath(t) for t in tests}
    may, keep = (list(dict.fromkeys(map(_as_git, result.get(key) or ()))) for key in ("may_change", "must_not_change"))
    change = [p for p in may if posixpath.normpath(p) not in fixed]
    edit = [p for p in change if exists(p)]
    create = [p for p in change if p not in edit]
    lines = [
        "ROLE: implement",
        f"TITLE: {_one_line(title)}",
        f"TASK: {result['problem']}",
        f"EVIDENCE: {result['evidence']}",
        *_list("REQUIREMENTS", [f"{r['id']} {r['text']}" for r in result["requirements"]]),
        *_list("LIMITS", result.get("limits")),
        *_list("HARD CASES", result.get("hard_cases")),
        f"UPKEEP: {result['upkeep']}",
        *([f"DO NOT TOUCH: {', '.join(keep)}"] if keep else []),
        f"EDIT: {', '.join(edit) or 'none'}",
        f"CREATE: {', '.join(create) or 'none'}",
        f"FIXED TESTS: {', '.join(tests)}",
        f"ACCEPT: {result['accept']}",
    ]
    return "\n".join(lines) + "\n"
