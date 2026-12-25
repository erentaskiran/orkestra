#!/usr/bin/env python3
"""Tests for repo/docs.
Run: python3 -I cli/tests/repo/test_docs.py -v"""
import argparse
import contextlib
import glob
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop import cli
from orkloop.loop import service
from orkloop.plan import jobs, spec
from orkloop.state import config, core, profile


ROOT = harness.ROOT
SKILL = "skills/orkestra/SKILL.md"
PROTOCOL = "skills/orkestra/references/protocol.md"
MODES = "skills/orkestra/references/modes.md"
DOCS = [SKILL, *sorted(os.path.relpath(p, ROOT) for folder in ("skills/orkestra", "cli")
                       for p in glob.glob(os.path.join(ROOT, folder, "references", "*.md")))]
FENCE = re.compile(r"^[ \t]*```")
SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.S)
QUOTED = re.compile(r"""(?<!\w)('[^']*'|"[^"]*")""")
CALL = re.compile(r"(?<![\w.-])(?:ORK|ork\.py|ork)\s+([a-z][a-z-]*)")
SECOND = re.compile(r"\s+([a-z][a-z-]*)")
FLAG = re.compile(r"(?<![\w-])--[a-z][a-z-]*")
SETTING = re.compile(r"(?<![\w./-])(?:loop|memory|budget|admission|notify|watchdog|limit|model)"
                     r"(?:\.(?:[a-z0-9_]+|<[a-z_]+>))+")
GROUPS = ("loop", "spec", "claim", "memory")
PROSE = ("owns", "checks", "command")


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


def flat(text):
    return " ".join(text.split())


def split_code(text):
    """The lines of the fenced blocks of `text` and the backtick spans of the rest."""
    lines, rest, fenced = [], [], False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
            rest.append("")
        elif fenced:
            lines.append(line)
        else:
            rest.append(line)
    spans = [m.group(2).strip() for part in re.split(r"\n[ \t]*\n", "\n".join(rest)) for m in SPAN.finditer(part)]
    return lines, spans


def calls(text):
    """(command words, flags) of every ork call in the code of `text`."""
    lines, spans = split_code(text)
    found = []
    for code in lines + spans:
        code = QUOTED.sub(" ", code)
        starts = [m for m in CALL.finditer(code) if m.group(1) not in PROSE]
        for m, end in zip(starts, [x.start() for x in starts[1:]] + [len(code)]):
            words, rest = (m.group(1),), m.end()
            second = SECOND.match(code, rest) if m.group(1) in GROUPS else None
            if second:
                words, rest = (*words, second.group(1)), second.end()
            found.append((words, FLAG.findall(code[rest:end])))
    return found


class Captured(Exception):
    def __init__(self, parser):
        super().__init__("parser built")
        self.parser = parser


def real_parser():
    """The parser ork.main builds; no command runs."""
    def capture(self, *args, **kwargs):
        raise Captured(self)

    with mock.patch.object(argparse.ArgumentParser, "parse_args", capture):
        try:
            cli.main(["plans"])
        except Captured as e:
            return e.parser
    raise AssertionError("ork.main built no parser")


def group(parser):
    """The subcommands action of `parser`, or None."""
    return next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)


def subcommands(parser):
    a = group(parser)
    return {name: a.made(name) for name in a.choices} if a else {}


def flags_of(parser):
    return {option for action in parser._actions for option in action.option_strings}


def every_flag(parser):
    return flags_of(parser).union(*(every_flag(child) for child in subcommands(parser).values()))


def problems(parser, text):
    """What the code of `text` names that `parser` does not have."""
    out = []
    for words, flags in calls(text):
        leaf, name = parser, " ".join(words)
        for word in words:
            leaf = subcommands(leaf).get(word)
            if leaf is None:
                break
        if leaf is None:
            out.append(f"no command: {name}")
        elif subcommands(leaf):
            out.append(f"no subcommand: {name}")
        else:
            out += [f"no flag of {name}: {flag}" for flag in flags if flag not in flags_of(leaf)]
    known = every_flag(parser)
    out += [f"no ork command has the flag {flag}" for span in split_code(text)[1] if span.startswith("--")
            for flag in FLAG.findall(QUOTED.sub(" ", span)) if flag not in known]
    return out


def settings(text):
    lines, spans = split_code(text)
    return [name for code in lines + spans for name in SETTING.findall(code)]


def section(text, heading, level="##"):
    """The part of `text` from the heading that starts with `heading` to the next heading of its level or above."""
    m = re.search(rf"^{level} {re.escape(heading)}.*?(?=^#{{1,{len(level)}}} |\Z)", text, re.M | re.S)
    return m.group(0) if m else ""


def fenced_blocks(text):
    return [block.splitlines() for block in re.findall(r"^```[^\n]*\n(.*?)^```", text, re.M | re.S)]


class DocsNameRealThings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parser = real_parser()

    def test_commands_and_flags_exist(self):
        found = sum(len(calls(read(name))) for name in DOCS)
        self.assertGreater(found, 100)
        self.assertEqual([f"{name}: {p}" for name in DOCS for p in problems(self.parser, read(name))], [])

    def test_settings_exist(self):
        found = [(name, key) for name in DOCS for key in settings(read(name))]
        self.assertGreater(len(found), 5)
        self.assertEqual([(name, key) for name, key in found
                          if key not in profile.CONFIG_KEYS and config.loop_key(key) is None], [])

    def test_the_check_finds_mistakes(self):
        for wrong in ("`ORK spec shw S`", "`ORK spec`", "`ORK nope <job>`", "`ORK loop resume <L-id> --take-suite`",
                      "`ORK task-add j 1\n--cover x`"):
            with self.subTest(wrong=wrong):
                self.assertTrue(problems(self.parser, wrong))
        self.assertEqual(problems(self.parser, "`ORK task-add j 1 --covers 'S-1=x --nope'`"), [])


class DocsCoverSpecsAndLoops(unittest.TestCase):
    def names_call(self, text, *words, flag=None):
        self.assertTrue(any(w == words and (flag is None or flag in f) for w, f in calls(text)),
                        f"no call {' '.join(words)} {flag or ''}")

    def has(self, part, text):
        self.assertTrue(part in flat(text), f"missing: {part}")

    def test_section_8_explains_specs_and_promises(self):
        text = section(read(PROTOCOL), "8. Specs and promises")
        self.assertTrue(text, "no section 8")
        subs = subcommands(subcommands(real_parser())["spec"])
        self.assertTrue(subs)
        for sub in subs:
            self.names_call(text, "spec", sub)
        self.names_call(text, "task-add", flag="--covers")
        code = [flat(span) for span in split_code(text)[1]]
        for word in ("built", "broken", "unproven", "stalled", "needs a look", "part", "manual"):
            self.assertIn(word, code)
        for word in ("built", "broken", "unproven", "stalled", "needs a look"):
            self.assertIn(word, spec.STATUSES)
        self.has("only the user approves", text)

    def test_full_send_leaves_promises_to_the_user(self):
        modes = read(MODES)
        text = modes[modes.index("\n## full send"):modes.index("\n## night")]
        self.has("only the user approves", text)
        self.has("protocol.md section 8", text)

    def test_skill_leads_to_the_new_sections(self):
        skill = read(SKILL)
        procedure = section(skill, "Procedure")
        self.names_call(procedure, "spec", "gaps")
        self.names_call(procedure, "task-add", flag="--covers")
        self.has("protocol.md section 8", skill)
        tool = section(skill, "The ork tool")
        self.has("exit 65", tool)
        self.has("protocol.md section 9", tool)

    def test_brief_template_has_the_promises_line(self):
        lines = next(b for b in fenced_blocks(read(PROTOCOL)) if b[0].startswith("ROLE: <implement | design>"))
        starts = [line.split(" ")[0] for line in lines]
        self.assertIn("PROMISES", starts)
        at = starts.index("PROMISES")
        self.assertLess(starts.index("SKILL:"), at)
        self.assertLess(at, starts.index("DECISIONS"))
        self.assertEqual(lines[at + 1], "- <ID> <promise text> PROOF: <proof>")

    def test_cards_have_the_promises_line(self):
        protocol = read(PROTOCOL)
        for card in ("6.3", "6.7"):
            with self.subTest(card=card):
                blocks = fenced_blocks(section(protocol, card, "###"))
                self.assertTrue(any(line.startswith("Promises: <repo> | ") for b in blocks for line in b))

    def test_section_9_explains_loops(self):
        text = section(read(PROTOCOL), "9. Loops")
        self.assertTrue(text, "no section 9")
        self.names_call(text, "loop", "enqueue")
        self.names_call(text, "brief-check")
        self.names_call(text, "task-set", flag="--loop")
        self.names_call(text, "loop", "resume", flag="--take-job-suite")
        for part in ("loop.ci.expect", "loop.ci.missing_min", "ci-missing", "65", "ork.db-wal", "ork.db-shm",
                     "backup/", "ork-loop-runner.service"):
            self.has(part, text)

    def test_each_rule_stands_in_one_place(self):
        docs = {name: flat(read(name)) for name in DOCS}
        for rule in ("spec approve", "spec accept", "--take-job-suite", "loop.ci.", "ork.db-wal"):
            with self.subTest(rule=rule):
                self.assertEqual([name for name, text in docs.items() if rule in text], [PROTOCOL])

    def test_models_are_current(self):
        for name in [*DOCS, "skills/orkestra-setup/SKILL.md"]:
            text = read(name)
            for old in ("Opus 5.5", "Sonnet 5.5", "opus-5-5", "sonnet-5-5"):
                with self.subTest(name=name, old=old):
                    self.assertFalse(old in text, f"{name} names {old}")
        table = section(read(PROTOCOL), "2. Models")
        for model in ("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"):
            self.has(model, table)


class DocsRestoreSteps(unittest.TestCase):
    def section_9(self):
        return section(read(PROTOCOL), "9. Loops").rstrip()

    def command(self):
        [command] = [m.group(2) for m in SPAN.finditer(self.section_9()) if m.group(2).startswith("mkdir")]
        self.assertNotIn("\n", command)
        self.assertIn(f"`{command}`", [line.strip() for line in self.section_9().splitlines()])
        return command

    def put(self, folder, name, text):
        with open(os.path.join(folder, name), "w") as f:
            f.write(text)

    def files(self, folder):
        out = {}
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if os.path.isfile(path):
                with open(path) as f:
                    out[name] = f.read()
        return out

    def restore(self, folder, command):
        p = subprocess.run(command, shell=True, cwd=folder, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_the_steps_stand_in_order(self):
        text = flat(self.section_9())
        at = []
        for part in ("ask before you restore", "systemctl --user stop ork-loop-runner.service", "mv ork.db*",
                     "cp backup/", "ORK loop cancel", "ORK reconcile",
                     "systemctl --user start ork-loop-runner.service", "`ORK loop resume <L-id>`",
                     "`ORK loop drain --off`"):
            self.assertIn(part, text)
            at.append(text.index(part))
        self.assertEqual(at, sorted(set(at)))
        self.assertIn("no loops", text)

    def test_the_command_restores_and_can_be_repeated(self):
        for extra in ((), ("ork.db-wal",), ("ork.db-shm",), ("ork.db-wal", "ork.db-shm")):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as d:
                backup = os.path.join(d, "backup")
                os.mkdir(backup)
                self.put(backup, "ork-2026-01-02.db", "newer")
                self.put(backup, "ork-2026-01-01.db", "older")
                first = {name: f"first {name}" for name in ("ork.db", *extra)}
                for name, text in first.items():
                    self.put(d, name, text)
                self.restore(d, self.command().replace("<date>", "2026-01-02"))
                self.assertEqual(self.files(d), {"ork.db": "newer"})
                self.assertEqual(self.files(os.path.join(d, "damaged-1")), first)
                second = {"ork.db": "newer", **{name: f"second {name}" for name in extra}}
                for name in extra:
                    self.put(d, name, second[name])
                self.restore(d, self.command().replace("damaged-1", "damaged-2").replace("<date>", "2026-01-01"))
                self.assertEqual(self.files(d), {"ork.db": "older"})
                self.assertEqual(self.files(os.path.join(d, "damaged-1")), first)
                self.assertEqual(self.files(os.path.join(d, "damaged-2")), second)

    def test_exit_65_prints_six_lines(self):
        err = io.StringIO()
        with mock.patch.object(jobs, "cmd_plans", side_effect=core.Damaged("damaged: test")), \
                contextlib.redirect_stderr(err):
            code = cli.main(["plans"])
        self.assertEqual(code, 65)
        state, unit = core.STATE, service.runner_unit()
        self.assertEqual(err.getvalue().splitlines(), [
            "damaged: test",
            "To restore: run no ork command until the copy is in place.",
            f"1. Stop the runner, also when it seems to be off: systemctl --user stop {unit}",
            f"2. Move ork.db out of {state} into a new folder, and ork.db-wal and ork.db-shm too when they are there; "
            "do not delete them.",
            f"3. Look again: if one of the three is in {state}, move it out too. Then copy the newest "
            f"{state}/backup/ork-<date>.db to {state}/ork.db.",
            "4. Run ork loops: it shows the loops as they were at the time of the copy; \"no loops\" means that the "
            "copy is not in place. Cancel each loop that you had cancelled after it: ork loop cancel L<id>. Only then "
            "run ork reconcile (it can merge open PRs), and cancel each loop whose task was merged after the copy.",
            f"5. Start the runner: systemctl --user start {unit}. It drains the queue and pauses the loops of the copy: "
            "then ork loop resume L<id> for each loop that is to go on, and ork loop drain --off. If it stops with exit 65 "
            "again, repeat from step 1 with the next older copy."])

    def test_section_9_stays_short(self):
        lines = self.section_9().splitlines()
        self.assertLessEqual(len(lines), 44)
        self.assertEqual([line for line in lines if len(line) > 90], [])

    def test_the_land_step_names_no_auto_merge(self):
        [step] = [line for line in section(read(SKILL), "Procedure").splitlines() if line.startswith("8. **Land.**")]
        self.assertNotIn("auto-merge", step)


class Pages(unittest.TestCase):
    """README.md is the front page, docs/ the manual: what they name exists, and every link leads somewhere."""
    NAMES = ["README.md", *sorted(os.path.relpath(p, ROOT) for p in glob.glob(os.path.join(ROOT, "docs", "*.md")))]
    LINKING = [*NAMES, "CONTRIBUTING.md"]
    MAX = 130
    ROW = re.compile(r"^\| `([a-z]+\.[a-z_.]+)` \| (.+?) \| ([PJTS ]+) \|$", re.M)

    def anchors(self, name):
        text = re.sub(r"^```.*?^```", "", read(name), flags=re.M | re.S)
        heads = re.findall(r"^#+ (.*)$", text, re.M)
        return {re.sub(r"[^\w\- ]", "", h.strip().lower()).replace(" ", "-") for h in heads}

    def test_readme_stays_short(self):
        n = len(read("README.md").splitlines())
        self.assertLessEqual(n, self.MAX, "the details belong to a page of docs/")

    def test_commands_and_flags_exist(self):
        parser = real_parser()
        found = [(name, words, flags) for name in self.NAMES
                 for words, flags in calls(re.sub(r"^```text\n.*?^```", "", read(name), flags=re.M | re.S))]
        self.assertGreater(len(found), 60)
        for name, words, flags in found:
            leaf = parser
            for word in words:
                leaf = subcommands(leaf).get(word)
                self.assertIsNotNone(leaf, f"{name}: no command {' '.join(words)}")
            for flag in flags:
                self.assertIn(flag, every_flag(leaf), f"{name}: {' '.join(words)}")

    def test_every_command_is_listed(self):
        parser = real_parser()
        want = {" ".join((name, sub)) for name, leaf in subcommands(parser).items() for sub in subcommands(leaf)}
        want |= {name for name, leaf in subcommands(parser).items() if not subcommands(leaf)}
        rows = re.findall(r"^\| [A-Z][^|]* \| (`.*) \|$", section(read("docs/cli.md"), "The `ork` CLI", "#"), re.M)
        listed = [word for row in rows for word in re.findall(r"`([^`]+)`", row) if not word.isdigit()]
        self.assertEqual(sorted(listed), sorted(want))

    def test_settings_have_their_defaults_and_levels(self):
        rows = self.ROW.findall(read("docs/configuration.md"))
        self.assertGreater(len(rows), 20)
        for key, default, levels in rows:
            with self.subTest(key=key):
                value, allowed = config.LOOP_KEYS[key][:2]
                self.assertEqual(levels.replace(" ", ""), allowed)
                if default.startswith("`"):
                    self.assertEqual(default.strip("`"), value)
                elif default.startswith("unset"):
                    self.assertEqual(value, "unset")

    def test_links_lead_somewhere(self):
        for name in self.LINKING:
            for link in re.findall(r"(?:\]\(|src(?:set)?=\")([^)\s\"]+)[)\"]", read(name)):
                if re.match(r"[a-z]+:", link):
                    continue
                path, _, anchor = link.partition("#")
                target = os.path.normpath(os.path.join(os.path.dirname(name), path)) if path else name
                with self.subTest(name=name, link=link):
                    self.assertTrue(os.path.exists(os.path.join(ROOT, target)))
                    if anchor:
                        self.assertIn(anchor, self.anchors(target))

    def test_every_page_is_in_the_list(self):
        index = read("docs/README.md")
        for name in self.NAMES:
            if name.startswith("docs/") and name != "docs/README.md":
                self.assertIn(f"]({name[5:]})", index)

    def test_the_protocol_leads_to_the_runner_service(self):
        self.assertIn("(`<checkout>/docs/setup.md`)", section(read(PROTOCOL), "9. Loops"))
        self.assertIn("ork-loop-runner.service", section(read("docs/setup.md"), "Run it as a service"))


class Issue344LazyParser(unittest.TestCase):
    """ork makes only the parsers of the chosen subcommand, and answers like a parser made of plain argparse."""
    LINES = ("--help", "", "bad", "-x loops", "loops --nope", "loops --json", "loop", "loop bad", "loop --help",
             "loop step L1 bad --unit 1", "loop show L1", "spec show --help", "task-add j", "claim approve x",
             "plan-set --help")

    @classmethod
    def setUpClass(cls):
        with mock.patch.object(cli, "Parser", argparse.ArgumentParser):
            cls.plain = real_parser()

    def answer(self, parser, argv):
        """(exit code, stdout, stderr, parsed values) of `parser` for `argv`."""
        out, err, code, values = io.StringIO(), io.StringIO(), None, None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                values = vars(parser.parse_args(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue(), values

    def made_by(self, argv):
        """The prog of every parser that ork.main makes for `argv`; no command runs."""
        made, init, parse = [], argparse.ArgumentParser.__init__, argparse.ArgumentParser.parse_args

        def counted(self, *args, **kwargs):
            init(self, *args, **kwargs)
            made.append(self.prog)

        def stop(self, *args, **kwargs):
            parse(self, *args, **kwargs)
            raise Captured(self)

        with mock.patch.object(argparse.ArgumentParser, "__init__", counted), \
                mock.patch.object(argparse.ArgumentParser, "parse_args", stop), \
                mock.patch.object(cli, "round_guard"), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises((Captured, SystemExit)):
            cli.main(argv)
        return made

    def paths(self, parser, before=()):
        """The words of every subcommand of a plain parser, nested ones too."""
        a = group(parser)
        for name, child in a.choices.items() if a else ():
            yield (*before, name)
            yield from self.paths(child, (*before, name))

    def same_texts(self, lazy, plain):
        self.assertEqual(list(group(lazy).choices), list(group(plain).choices))
        self.assertEqual(lazy.format_usage(), plain.format_usage())
        self.assertEqual(lazy.format_help(), plain.format_help())

    def test_only_the_chosen_parsers_are_made(self):
        for line, made in (("loops", ["ork", "ork loops"]), ("loop show L1", ["ork", "ork loop", "ork loop show"]),
                           ("bad", ["ork"])):
            with self.subTest(line=line):
                self.assertEqual(self.made_by(line.split()), made)

    def test_answers_are_those_of_plain_argparse(self):
        self.assertIs(type(self.plain), argparse.ArgumentParser)
        for line in self.LINES:
            with self.subTest(line=line):
                self.assertEqual(self.answer(real_parser(), line.split()), self.answer(self.plain, line.split()))

    def test_every_help_text_is_that_of_plain_argparse(self):
        paths = list(self.paths(self.plain))
        self.assertEqual({path[0] for path in paths if len(path) > 1}, set(GROUPS))
        for path in paths:
            with self.subTest(command=" ".join(path)):
                got = self.answer(real_parser(), [*path, "--help"])
                self.assertEqual(got[0], 0)
                self.assertEqual(got, self.answer(self.plain, [*path, "--help"]))

    def test_a_chosen_command_keeps_its_place(self):
        lazy = real_parser()
        for line in ("loops --json", "loop show L1", "loops --json"):
            with self.subTest(line=line):
                self.assertEqual(self.answer(lazy, line.split()), self.answer(self.plain, line.split()))
                self.same_texts(lazy, self.plain)
        self.same_texts(group(lazy).choices["loop"], group(self.plain).choices["loop"])


if __name__ == "__main__":
    unittest.main()
