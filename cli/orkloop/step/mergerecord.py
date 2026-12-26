"""The record of what a merged pull request of a loop changed: loops/L<id>/merged.json and merged.diff."""
import contextlib
import json
import os
import subprocess
import tempfile

from ..forge import gitea, pull
from ..loop import post
from ..round import dossier
from ..sandbox.isolation import git_safe_args
from ..state import core


DIFF_LIMIT = 5 * 1024 * 1024
NO_TIME = "0001-01-01T00:00:00Z"


@contextlib.contextmanager
def _unconfigured(repo, head):
    """The environment of a git that reads the objects of repo and the .gitattributes of head, but no configuration:
    not the user's and not the one of repo, where a diff driver could change what is stored."""
    objects = core.git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    object_format = core.git(repo, "rev-parse", "--show-object-format")
    with tempfile.TemporaryDirectory() as bare:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("GIT_CONFIG") and k not in ("GIT_COMMON_DIR", "GIT_DIFF_OPTS", "GIT_EXTERNAL_DIFF")}
        env.update(HOME=bare, XDG_CONFIG_HOME=bare, GIT_CONFIG_NOSYSTEM="1", GIT_ATTR_NOSYSTEM="1", GIT_DIR=bare)
        subprocess.run(["git", "init", "-q", "--bare", "--template=", f"--object-format={object_format}", bare],
                       env=env, stdin=subprocess.DEVNULL, capture_output=True, check=True)
        env.update(GIT_OBJECT_DIRECTORY=objects, GIT_ATTR_SOURCE=head)
        yield env


def _diff_command(base, head, *form):
    return ["git", *git_safe_args(), "--no-replace-objects", "diff-tree", "-r", "--no-renames", "--no-ext-diff",
            "--no-textconv", *form, base, head]


def _diff_tree(env, base, head, *form):
    cmd = _diff_command(base, head, *form)
    with tempfile.TemporaryFile() as err, subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL,
                                                           stdout=subprocess.PIPE, stderr=err) as p:
        out = p.stdout.read(DIFF_LIMIT + 1)
        size = len(out)
        if "--numstat" in form:
            out += p.stdout.read()
        else:
            while chunk := p.stdout.read(1 << 20):
                size += len(chunk)
        if p.wait():
            err.seek(0)
            raise core.Failed(f"git diff-tree failed: {core.tail(err.read().decode(errors='replace'), 3)}")
    return out, size


def _changed_files(env, base, head):
    files = []
    for entry in _diff_tree(env, base, head, "-z", "--numstat")[0].split(b"\0"):
        if entry:
            added, deleted, path = entry.split(b"\t", 2)
            files.append({"path": os.fsdecode(path), "added": None if added == b"-" else int(added),
                          "deleted": None if deleted == b"-" else int(deleted)})
    return files


def _stored_diff(env, base, head):
    """(the first DIFF_LIMIT bytes of the diff at most, cut at a line end, the number of bytes left out)."""
    out, size = _diff_tree(env, base, head, "-p", "--full-index")
    if size > DIFF_LIMIT:
        out = out[:DIFF_LIMIT]
        out = out[:out.rfind(b"\n") + 1] or out
    return out, size - len(out)


def _given(value):
    return None if value in ("", NO_TIME) else value


def _check_row(name, result, started, ended, link):
    return {"name": name, "result": result, "started": _given(started), "ended": _given(ended), "link": _given(link)}


def _pr_check_rows(job, at):
    """The checks of the merged pull request at['pr'] as the record holds them; Failed when the forge gave no answer
    that can be read, so that unread checks never look like no checks."""
    if job["landing"] == "gitea":
        status, body = gitea.Gitea(job["repo"]).call("GET", f"/commits/{at['head']}/status")
        if status != 200 or not isinstance(body, dict) or "statuses" not in body \
                or not isinstance(body["statuses"], (list, type(None))):
            raise core.Failed(f"Gitea gave no commit statuses (HTTP {status})")
        return [_check_row(x.get("context"), x.get("status"), x.get("created_at"),
                           None if x.get("status") == "pending" else x.get("updated_at"), x.get("target_url"))
                for x in body["statuses"] or []]
    code, out = pull.gh("pr", "checks", str(at["pr"]), "--json", "name,state,startedAt,completedAt,link",
                        repo=job["repo"], check=False)
    checks = pull.read_checks(out)
    if checks is None:
        if "no checks reported" in out:
            return []
        raise core.Failed(f"GitHub gave no checks: {pull.first_line(out)}")
    return [_check_row(x.get("name"), x.get("state"), x.get("startedAt"), x.get("completedAt"), x.get("link"))
            for x in checks]


def _recorded(path, head):
    try:
        with open(path, "rb") as f:
            old = json.load(f)
    except (OSError, ValueError):
        return False
    return isinstance(old, dict) and old.get("head") == head and old.get("checks") is not None


def _store_record(job, lid, at):
    """Write loops/L<lid>/merged.diff and then merged.json for the merged pull request of at. A merged.json that is
    there is removed first, so that it never stands beside the diff of another record. Raises when something could
    not be stored; with unread checks the rest is stored first, with checks null."""
    folder = os.path.join(core.STATE, "loops", f"L{lid}")
    record_path, diff_path = os.path.join(folder, "merged.json"), os.path.join(folder, "merged.diff")
    if _recorded(record_path, at["head"]) and os.path.isfile(diff_path):
        return
    repo, head = job["repo"], at["head"]
    base = core.git(repo, "--no-replace-objects", "merge-base", at["base_sha"], head)
    with _unconfigured(repo, head) as env:
        files = _changed_files(env, base, head)
        diff, missing = _stored_diff(env, base, head)
    unread = checks = None
    try:
        checks = _pr_check_rows(job, at)
    except Exception as e:
        unread = e
    with contextlib.suppress(FileNotFoundError):
        os.unlink(record_path)
    dossier._write_atomic(diff_path, diff)
    record = {"base": base, "head": head, "files": files, "checks": checks, "diff_missing": missing}
    dossier._write_atomic(record_path, json.dumps(record).encode())
    if unread:
        raise unread


def keep(c, loop, at):
    """_store_record for a loop whose pull request is merged. Whatever keeps it from being stored is told once and
    changes nothing else. The caller holds no lock."""
    try:
        job = core.get_job(c, loop["job"])
        if not at["pr"] or job["landing"] not in ("pr", "gitea"):
            return
        _store_record(job, loop["id"], at)
    except Exception as e:
        why = pull.first_line(str(e))
        with core.locked():
            if not c.execute("SELECT 1 FROM outbox WHERE kind='notify' AND loop=? AND json_extract(payload, "
                             "'$.reason')='record-failed'", (loop["id"],)).fetchone():
                post.outbox_add(c, "notify", loop["id"], {
                    "loop": loop["id"], "reason": "record-failed",
                    "text": f"L{loop['id']} {loop['job']} T{loop['n']}: merged, but the record of the change is not "
                            f"complete: {why}"})
            c.commit()
