"""The claim of an issue: the ref refs/ork/issues/<n> at origin belongs to one ork at a time.

It points to a commit that is made only from the id of the state folder, so everything that this ork took is its own, also
after a kill or with an older ork.db. A push names the value it expects, so the server lets one of two win; whether a push
worked is told only by reading the ref again."""
import os
import re
import subprocess

from ..state import core
from ..state.core import Failed, Refused


SECONDS = 60
ID_FILE = "claim-id"


def lock():
    """Held by the caller around a look at a claim and the write that follows from it. Take it before a repo lock and before
    the state lock, never while one of them is held."""
    return core.locked("issue-claim")


def _ref(number):
    return f"refs/ork/issues/{number}"


def _words(text):
    """All of text in one line without control characters: an outage or the word of a hook can stand in any line of it."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())


def _origin(repo, *args):
    return core.sh(["git", "-C", repo, *args], check=False, limit=SECONDS)


def _state_id():
    """The id of the state folder. A link puts it in place whole and never over another one."""
    path = os.path.join(core.STATE, ID_FILE)
    if not os.path.exists(path):
        os.makedirs(core.STATE, exist_ok=True)
        new = f"{path}.{os.getpid()}"
        with open(new, "w") as f:
            f.write(os.urandom(16).hex() + "\n")
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(new, path)
        except FileExistsError:
            pass
        finally:
            os.remove(new)
    with open(path, errors="replace") as f:
        found = f.read().strip()
    if not re.fullmatch("[0-9a-f]{32}", found):
        raise Failed(f"{path} does not hold the id of this ork: 32 characters of 0-9 and a-f")
    return found


def _local(repo, *args, text=""):
    p = subprocess.run(["git", "-C", repo, *args], input=text, capture_output=True, text=True, errors="replace")
    if p.returncode:
        raise Failed(f"a claim cannot be written into {repo}: {_words(p.stderr)}")
    return p.stdout.strip()


def own(repo):
    """The commit of this state folder, written into repo. It is written as text, because git commit-tree adds what the
    settings of the user say."""
    write = lambda kind, text: _local(repo, "hash-object", "-t", kind, "-w", "--stdin", text=text)
    who = "ork <ork@localhost> 0 +0000"
    return write("commit", f"tree {write('tree', '')}\nauthor {who}\ncommitter {who}\n\nork {_state_id()}\n")


def holder(repo, number):
    """The commit that has the claim at origin, "" when nobody has it. git ls-remote also gives refs whose name only ends
    like this one."""
    code, out = _origin(repo, "ls-remote", "origin", _ref(number))
    if code:
        raise Failed(f"the claim {_ref(number)} cannot be read: {_words(out)}")
    found = re.search(rf"([0-9a-f]{{40,64}})\t{_ref(number)}$", out, re.M)
    return found[1] if found else ""


def _change(repo, number, old, what):
    """(the holder after a push of the refspec what in the place of old, what git said to the push)."""
    said = _words(_origin(repo, "push", "-q", "--no-verify", "--no-signed", "--no-recurse-submodules",
                          f"--force-with-lease={_ref(number)}:{old}", "origin", what)[1])
    try:
        return holder(repo, number), said
    except Failed as e:
        raise Failed(f"{e}" + (f"; the push before it: {said}" if said else "")) from None


def take(repo, number, old=""):
    """"" when this state has the claim now, else the commit that has it. old is the commit it may take the place of. The push
    goes from a ref of its own with a pattern, because git takes a plain name that origin does not have for a branch whose
    name ends like it."""
    mine, folder = own(repo), f"refs/ork/own-{number}"
    _local(repo, "update-ref", f"{folder}/{number}", mine)
    try:
        now, said = _change(repo, number, old, f"{folder}/*:{_ref('*')}")
    finally:
        _local(repo, "update-ref", "-d", f"{folder}/{number}")
    if old and not now:
        raise Refused(f"the claim of issue #{number} was freed meanwhile; run it again")
    if now == old:
        raise Failed(f"did not take the claim {_ref(number)}: {said or 'origin does not show it after the push'}")
    return "" if now == mine else now


def free(repo, number):
    """Take the own claim away from origin; that of another ork stays."""
    mine = own(repo)
    if holder(repo, number) != mine:
        return
    now, said = _change(repo, number, mine, f":{_ref(number)}")
    if now == mine:
        raise Failed(f"did not free the claim {_ref(number)}: {said or 'origin still shows it after the push'}")


def foreign(repo, number):
    """None when this state has the claim now, taken or kept, else one line that says who has it and the way out."""
    now = holder(repo, number)
    if now != own(repo):
        now = now or take(repo, number)
        if now:
            return _taken(number, now)
    return None


def elsewhere(repo, number):
    """The line of foreign when another ork has the claim, else None. This only reads: a claim that nobody has stays free,
    because work by hand has no loop whose end would free it. A landing asks with the repo lock held, for which the start step
    waits while it holds lock(), so this does not take lock(): _state_id makes the id safely without it."""
    now = holder(repo, number)
    return _taken(number, now) if now and now != own(repo) else None


def _taken(number, claim):
    return (f"issue #{number} is taken by another ork (claim {claim[:12]}); wait until its loop has ended, or move the claim to "
            f"this ork with ork issue take {number} and go on here")


def own_way_out(_repo, number):
    """What a person can do about an own claim that stays at origin."""
    return (f"A new ork issue {number} on this machine works all the same; to let another ork have the issue, run ork issue take "
            f"{number} there")
