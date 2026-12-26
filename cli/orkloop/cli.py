"""ork: orkestra's state and git tool.

Orkestra (the main agent) starts workers and talks with the user. Everything else
that is mechanical lives here: jobs, tasks, attempts (one per worker run),
worktrees, verification, the review round limit, landing (PR or local merge),
cleanup and reconciliation, and the plans themselves (goal, decisions, notes,
tasks) and mode runs. One SQLite file on this machine is the only source.

Not tied to any agent harness: ork never starts a worker. It makes the
worktree, orkestra starts a worker in it however it likes, and records the
worker's thread id with `ork attempt-set`.

Environment (for tests and other machines):
  ORK_STATE      state dir   (default ~/.local/state/orkestra)
  ORK_WORKTREES  worktrees   (default ~/.local/share/orkestra/worktrees)
  ORK_BRIEFS     briefs      (default ~/.local/share/orkestra/briefs, or ORK_STATE/briefs when ORK_STATE
                 is set; ork writes every brief here from the database, so a reboot or a lost /tmp
                 loses nothing)
  ORK_NOW        "YYYY-MM-DD HH:MM" to pretend the clock says that (tests)
  ORK_GH         gh binary   (default gh)
  ORK_GITEA_ENV  Gitea token file (default ~/.config/orkestra/gitea.env; KEY=VALUE lines
                 GITEA_URL, GITEA_USER, GITEA_TOKEN; read only when mode 0600 and yours;
                 optional GITEA_IGNORE_CHECKS and GITEA_REVIEWERS, comma lists, both
                 empty by default)
  ORK_POLL_SECONDS  sleep between polls of `ork pr --wait` (default 30)

Exit codes: 0 ok, 1 check failed (the output says why), 2 bad usage or state,
3 refused by a rule (round limit, unsafe delete, ...), 65 ork.db is damaged
(any command; the runner's unit is not restarted).
"""
import argparse
import os
import sqlite3
import sys

from .loop import service
from .plan import spec
from .state import core, integrity
from .attempt.clean import args_clean, args_cleanup
from .attempt.create import args_attempt_new, args_attempt_set, args_attempt_show
from .attempt.landing import args_land
from .attempt.preflight import args_preflight
from .attempt.review import args_review
from .attempt.settle import args_reconcile
from .attempt.verify import args_verify
from .brief.dispatch import args_dispatch
from .brief.lint import args_brief_check
from .claims.claimflow import args_claim_approve, args_claim_list, args_claim_refuse
from .forge.gh_login import args_gh_login
from .forge.gitea import args_git_credential
from .forge.gitea_pr import args_pr
from .loop.byhand import args_heavy
from .loop.loose import args_loose
from .loop.control import args_loop_answer, args_loop_cancel, args_loop_drain, args_loop_resume
from .loop.endcommand import args_loop_end_command
from .loop.issue import args_issue
from .loop.listing import args_loop_show, args_loops
from .loop.live import args_live
from .loop.needs import args_setup
from .loop.post import args_loop_event, args_loop_say, args_memory_accept, args_memory_list, args_memory_reject
from .loop.queue import args_loop_enqueue, args_loop_pause
from .loop.service import args_loop_runner
from .loop.service_switch import args_service
from .loop.result import args_result
from .loop.snapshot import args_snapshot
from .loop.tick import args_loop_start
from .loop.versions import args_install
from .plan.close import args_close, args_discard, args_followups
from .plan.jobs import args_plan_move, args_plan_new, args_plan_set, args_plans
from .plan.notes import args_decide, args_note, args_note_close, args_program_new, args_program_show
from .plan.runs import args_run_end, args_run_note, args_run_show, args_run_start
from .plan.show import args_plan_show
from .plan.status import args_log, args_status
from .plan.tasks import args_ready, args_task_add, args_task_set, args_uses
from .plan.watch import args_handoff, args_watchdog
from .round.agent_token import args_token
from .state.config import args_loop_config
from .state.core import Failed, Refused, Usage
from .state.profile import args_config_set, args_config_show
from .step.kinds import args_loop_step


ROUND_READ_ONLY = {"plans", "plan-show", "program-show", "run-show", "attempt-show", "uses", "ready", "status",
                   "log", "config-show", "handoff", "loops", "loop show", "loop config", "loop event",
                   "memory list", "spec show", "spec gaps"}


def round_guard(argv):
    """S2: with ORK_ROUND set and ORK_ROUND_STATE equal to the state dir this ork resolves, refuse every command
    not in ROUND_READ_ONLY (unknown ones too), before argparse sees it. Another state dir is not affected."""
    rs = os.environ.get("ORK_ROUND_STATE")
    if not os.environ.get("ORK_ROUND") or not rs or os.path.realpath(core.STATE) != os.path.realpath(
            os.path.expanduser(rs)):
        return
    words = [w for w in argv if not w.startswith("-")]
    name = " ".join(words[:2]) if words[:1] in (["loop"], ["memory"], ["spec"]) else " ".join(words[:1])
    if name not in ROUND_READ_ONLY:
        raise Refused(f"`ork {name}` from an agent round (ORK_ROUND) against its own state dir {core.STATE} (S2)")


class Later:
    """Stands in for a parser that is not made yet: it stores the calls made on it, and build() repeats them, in
    order, on the real object. What a call returns is a Later too, built on what the real call returned."""

    def __init__(self, **kwargs):
        self.kwargs, self.calls = kwargs, []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            later = Later()
            self.calls.append((name, args, kwargs, later))
            return later
        return call

    def build(self, real):
        for name, args, kwargs, later in self.calls:
            later.build(getattr(real, name)(*args, **kwargs))


class Subcommands(argparse._SubParsersAction):
    """Knows the name and help of every subcommand, and makes the parser of one only when it is chosen."""

    def add_parser(self, name, **kwargs):
        if "help" in kwargs:
            self._choices_actions.append(self._ChoicesPseudoAction(name, (), kwargs.pop("help")))
        self._name_parser_map[name] = later = Later(**kwargs)
        return later

    def made(self, name):
        """The real parser of `name`. argparse refuses a name it has, so it adds this one to an empty map; the full
        map keeps its order."""
        names = self._name_parser_map
        later = names[name]
        if isinstance(later, Later):
            self._name_parser_map = {}
            try:
                names[name] = super().add_parser(name, **later.kwargs)
            finally:
                self._name_parser_map = names
            later.build(names[name])
        return names[name]

    def __call__(self, parser, namespace, values, option_string=None):
        if values[0] in self._name_parser_map:
            self.made(values[0])
        super().__call__(parser, namespace, values, option_string)


class Parser(argparse.ArgumentParser):
    """An ArgumentParser with Subcommands; argparse gives the subparsers the same class."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.register("action", "parsers", Subcommands)


def main(argv=None):
    try:
        round_guard(sys.argv[1:] if argv is None else argv)
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr); return 3
    p = Parser(prog="ork", description=__doc__.split("\n\n")[0])
    s = p.add_subparsers(dest="cmd", required=True)

    args_plan_new(s)
    args_plan_set(s)
    args_git_credential(s)
    args_plan_move(s)
    args_plans(s)
    args_plan_show(s)
    args_program_new(s)
    args_program_show(s)
    args_decide(s)
    args_note(s)
    args_note_close(s)
    args_run_start(s)
    args_run_note(s)
    args_run_show(s)
    args_run_end(s)
    args_task_add(s)
    args_task_set(s)
    args_issue(s)
    x = s.add_parser("loop", help="ork loop commands")
    ls = x.add_subparsers(dest="loop_cmd", required=True)
    args_loop_config(ls)
    args_loop_step(ls)
    args_loop_start(ls)
    args_loop_runner(ls)
    args_loop_show(ls)
    args_loop_enqueue(ls)
    args_loop_pause(ls)
    args_loop_resume(ls)
    args_loop_answer(ls)
    args_loop_cancel(ls)
    args_loop_end_command(ls)
    args_loop_drain(ls)
    args_loop_say(ls)
    args_loop_event(ls)
    args_loops(s)
    args_snapshot(s)
    args_live(s)
    args_result(s)
    args_setup(s)
    args_heavy(s)
    args_loose(s)
    args_service(s)
    args_install(s)
    x = s.add_parser("claim", help="issues and tasks the loops' agents proposed: list, approve, refuse")
    cs = x.add_subparsers(dest="claim_cmd", required=True)
    args_claim_list(cs)
    args_claim_approve(cs)
    args_claim_refuse(cs)
    x = s.add_parser("memory", help="distilled lessons.md and reviewer.md entries: list, accept, reject")
    ms = x.add_subparsers(dest="memory_cmd", required=True)
    args_memory_list(ms)
    args_memory_accept(ms)
    args_memory_reject(ms)
    spec.add_parser(s)

    args_attempt_show(s)
    args_uses(s)
    args_ready(s)
    args_attempt_new(s)
    args_preflight(s)
    args_brief_check(s)
    args_dispatch(s)
    args_attempt_set(s)
    args_verify(s)
    args_review(s)
    args_land(s)
    args_gh_login(s)
    args_pr(s)
    args_reconcile(s)
    args_clean(s)
    args_discard(s)
    args_cleanup(s)
    args_followups(s)
    args_watchdog(s)
    args_handoff(s)
    args_close(s)
    args_token(s)
    args_config_set(s)
    args_config_show(s)
    args_status(s)
    args_log(s)
    a = p.parse_args(argv)
    try:
        try:
            a.f(a)
        except sqlite3.DatabaseError as e:
            integrity.stop_if_damaged(e)
            raise
    except core.Damaged as e:
        print(e, file=sys.stderr)
        print("To restore: run no ork command until the copy is in place.\n"
              f"1. Stop the runner, also when it seems to be off: systemctl --user stop {service.old_unit() or service.runner_unit()}\n"
              f"2. Move ork.db out of {core.STATE} into a new folder, and ork.db-wal and ork.db-shm too when they are there;"
              " do not delete them.\n"
              f"3. Look again: if one of the three is in {core.STATE}, move it out too. Then copy the newest"
              f" {core.STATE}/backup/ork-<date>.db to {core.STATE}/ork.db.\n"
              "4. Run ork loops: it shows the loops as they were at the time of the copy; \"no loops\" means that the"
              " copy is not in place. Cancel each loop that you had cancelled after it: ork loop cancel L<id>. Only then"
              " run ork reconcile (it can merge open PRs), and cancel each loop whose task was merged after the copy.\n"
              f"5. Start the runner: systemctl --user start {service.old_unit() or service.runner_unit()}. It drains the queue and pauses the"
              " loops of the copy: then ork loop resume L<id> for each loop that is to go on, and ork loop drain --off."
              " If it stops with exit 65 again, repeat from step 1 with the next older copy.", file=sys.stderr)
        return core.DAMAGED_EXIT
    except Failed as e:
        print(e, file=sys.stderr); return 1
    except Usage as e:
        print(f"ork: {e}", file=sys.stderr); return 2
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr); return 3
    return 0
