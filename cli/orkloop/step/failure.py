"""The excerpt of a failed test run, here or in the log of a CI job, that a green round gets."""
import re


UNITTEST_HEAD = re.compile(r"(?:FAIL|ERROR): (\S+ \(.+\))\s*$")
PYTEST_FAILED = re.compile(r"FAILED (\S+::\S+)")
UNITTEST_ID = re.compile(r"(?:FAIL|ERROR): (\S+ \([\w.<>]+\))(?: [\[(].*)?\s*$")
UNITTEST_MARK = re.compile(r"(?:FAIL|ERROR): ")
UNITTEST_COUNT = re.compile(r"FAILED \((.*)\)\s*$")
PYTEST_NAMED = re.compile(r"(?:(?:FAILED|ERROR) ([^\s\[]+?::[^\s\[]+(?:\[.*?\])?)|ERROR (\S+\.py))(?= - |\s*$)")
PYTEST_MARK = re.compile(r"(?:FAILED|ERROR) \S.*(?:::|\.py(?: - |\s*$))")
PYTEST_COUNT = re.compile(r"(?:=+ )?(\d+ [a-z ]+(?:, \d+ [a-z ]+)*) in [\d.]+s")
TEST_FAILED_CODES = (1, 2)
RULE = re.compile(r"(?:={10,}|-{10,})\s*$")
LOG_STAMP = re.compile(r"^(?:[^\t]*\t[^\t]*\t)?\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?")
ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
                     r"|\^\[\[(?:[\d;]*[mK]|\??\d[\d;]*[A-Za-z])")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]")
WORKSPACE = re.compile(r"(?:/[^/\s'\"]+){1,6}?/_?work/([^/\s'\"]+)/\1/")
STEP_START, STEP_END = "##[group]Run ", "##[error]Process completed with exit code"
SIGN = re.compile(r"\b(?:FAIL(?:ED|URES?)?|panicked|not ok|[Aa]ssert(?:ion)?|\w*(?:Error|Exception))\b"
                  r"|(?i:(?<!\b0 )(?<!\bno )\berror\b)|^E\s")
WIDTH, LIMIT, IDS = 1000, 20000, 4000


def failure_excerpt(text, block_lines=40, max_blocks=10, tail_lines=10):
    """(ids, excerpt) for the output of a test command (#182): ids are the failing tests named by unittest FAIL:/ERROR:
    headers and pytest FAILED lines, in order of appearance, once each. The excerpt holds the `failed: <files>`
    lines, each unittest block (header and traceback, cut at block_lines) up to max_blocks, the pytest FAILED and
    `E   ` lines, then the last tail_lines lines. With no ids and no `failed:` line it is the plain tail. Each line is cut
    to WIDTH and the excerpt to LIMIT characters: it stands in every later prompt, and a prompt that has no room for the
    newest failure shows only its first line. Over LIMIT each block loses its own middle first, so that every failure
    shown keeps its name and its error. The ids are whole."""
    lines = (text or "").splitlines()
    ids, blocks, extra, failed = [], [], [], []
    i = 0
    while i < len(lines):
        line = lines[i]
        m = UNITTEST_HEAD.match(line)
        if m:
            j = i + 1
            if j < len(lines) and RULE.match(lines[j]):
                j += 1
            end = j
            while end < len(lines) and not RULE.match(lines[end]) and not lines[end].startswith("Ran "):
                end += 1
            block = [line] + lines[j:end]
            if len(block) > block_lines:
                block = block[:block_lines] + [f"... ({len(block) - block_lines} more lines)"]
            blocks.append(block)
            if m.group(1) not in ids:
                ids.append(m.group(1))
            i = end
            continue
        m = PYTEST_FAILED.match(line)
        if m:
            extra.append(line)
            if m.group(1) not in ids:
                ids.append(m.group(1))
        elif line.startswith("E   "):
            extra.append(line)
        elif line.startswith("failed:") and line not in failed:
            failed.append(line)
        i += 1
    tail = lines[-tail_lines:] if tail_lines > 0 else []
    if not ids and not failed:
        return ids, _middle_out(_clipped(tail), LIMIT)
    if len(blocks) > max_blocks:
        extra.insert(0, f"... ({len(blocks) - max_blocks} more failing blocks)")
    shown, first = [_clipped(block) for block in blocks[:max_blocks]], [_clipped(failed)] if failed else []
    end = _clipped([*extra, "--- tail ---", *(tail or [""])])
    room = max(LIMIT - len("".join(first)) - len(end), LIMIT // 2)
    if sum(map(len, shown)) > room:
        shown = [_middle_out(block, room // len(shown) - 50) for block in shown]
    return ids, _middle_out("\n".join([*first, *shown, end]), LIMIT)


def failing_names(rc, out):
    """The ids of every test that the output of a failed test command names, each once; None when the list could lack
    a failure: another exit code than that of failed tests, no name at all, a header or line in a form that is not
    read here, one pytest id with two messages in a run, or fewer names than the summary of unittest or pytest counts."""
    if rc not in TEST_FAILED_CODES:
        return None
    lines = ESCAPES.sub("", out or "").splitlines()
    names, shown, unittest_seen, unittest_due, pytest_seen, pytest_due = [], {}, 0, 0, 0, 0
    for i, line in enumerate(lines):
        head, named = UNITTEST_ID.match(line), PYTEST_NAMED.match(line)
        count, total = UNITTEST_COUNT.match(line), PYTEST_COUNT.match(line)
        if head:
            unittest_seen += 1
            names.append(head.group(1))
        elif named:
            if shown.setdefault(named.group(), line) != line:
                return None
            pytest_seen += 1
            names.append(named.group(1) or named.group(2))
        elif line.startswith("SUBFAIL") or PYTEST_MARK.match(line):
            return None
        elif UNITTEST_MARK.match(line) and i and lines[i - 1].startswith("====="):
            return None
        elif count:
            if "unexpected successes" in count.group(1):
                return None
            unittest_due += sum(int(n) for n in re.findall(r"\b(?<!expected )(?:failures|errors)=(\d+)", count.group(1)))
        elif total:
            shown.clear()
            pytest_due += sum(int(n) for n, word in re.findall(r"(\d+) (\w+)", total.group(1))
                              if word in ("failed", "error", "errors"))
    if not names or unittest_seen < unittest_due or pytest_seen < pytest_due:
        return None
    return list(dict.fromkeys(names))


def _dotted(name):
    """A test id of unittest or pytest in the form of a JUnit report."""
    if name.endswith(")") and " (" in name:
        method, inner = name[:-1].split(" (", 1)
        return inner if inner.split(".")[-1] == method else f"{inner}.{method}"
    path, *rest = name.split("::")
    if path.endswith(".py"):
        return ".".join([path.removesuffix(".py").replace("/", "."), *rest])
    return name


def _short(test_id):
    return test_id.split("[", 1)[0].rsplit(".", 1)[-1]


def not_on_base(names, known, red):
    """names without the tests that failed on the base (red: their ids there, known: all ids there); None when a name
    cannot be told apart from one of them."""
    short, out = {_short(t) for t in red}, []
    for name in names:
        dotted = _dotted(name)
        if name in red or dotted in red:
            continue
        if name not in known and dotted not in known and _short(dotted) in short:
            return None
        out.append(name)
    return out


def failure_text(what, rc, cmd, out):
    """The text of a failed command (#182): `<what> (exit <rc>):` and the failing test ids, in at most IDS characters,
    `$ <cmd>`, the excerpt."""
    ids, excerpt = failure_excerpt(out)
    return f"{what} (exit {rc}):{' ' + _clip(', '.join(ids), IDS) if ids else ''}\n$ {cmd}\n{excerpt}"


def log_text(log):
    """The output of the step that failed, out of the log of a CI job as gh prints it: without gh's columns and time
    stamps, terminal escapes (gh writes ESC as ^[) and control characters, paths in the runner's checkout relative to
    it. A log without the marks of GitHub's runner stays whole."""
    lines = []
    for raw in log.split("\n"):
        line = ESCAPES.sub("", LOG_STAMP.sub("", raw)).rstrip("\r").rsplit("\r", 1)[-1]
        lines.append(WORKSPACE.sub("", CONTROL.sub("", line)))
    end = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].startswith(STEP_END)), len(lines) - 1)
    start = next((i for i in range(end, -1, -1) if lines[i].startswith(STEP_START)), 0)
    return "\n".join(lines[start:end + 1]).strip("\n")


def _clip(line, width):
    if len(line) <= width:
        return line
    mark = " [...] "
    head = (width - len(mark)) * 2 // 3
    return line[:head] + mark + line[-(width - len(mark) - head):]


def _middle_out(text, limit):
    half = limit // 2
    if len(text) <= limit:
        return text
    return f"{text[:half]}\n[... {len(text) - 2 * half} characters left out ...]\n{text[-half:]}"


def _clipped(lines):
    return "\n".join(_clip(x, WIDTH) for x in lines)


def log_excerpt(text, limit=4000, width=300):
    """(headline, excerpt) of log_text's output, for any test runner: the lines with a word of failure (SIGN) and those
    around them, then the last ten lines; without such a line the last forty. Each line is cut to width, and an
    excerpt over limit characters loses its middle. The headline is the first three such lines."""
    lines = [_clip(x, width) for x in text.split("\n")]
    hits = [i for i, x in enumerate(lines) if SIGN.search(x) and not x.startswith("##[")]
    keep = set(range(max(0, len(lines) - (10 if hits else 40)), len(lines)))
    for i in hits:
        keep.update(range(max(0, i - 3), min(len(lines), i + 9)))
    out, last = [], -1
    for i in sorted(keep):
        if out and i != last + 1:
            out.append("...")
        out.append(lines[i])
        last = i
    excerpt = _middle_out("\n".join(out), limit)
    shown = [lines[i] for i in hits[:3]] or [x for x in lines if x.strip() and not x.startswith("##[")][-1:]
    return "; ".join(_clip(" ".join(x.split()), 160) for x in shown), excerpt
