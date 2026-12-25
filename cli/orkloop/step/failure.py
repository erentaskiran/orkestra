"""The excerpt of a failed test run, here or in the log of a CI job, that a green round gets."""
import re


UNITTEST_HEAD = re.compile(r"(?:FAIL|ERROR): (\S+ \(.+\))\s*$")
PYTEST_FAILED = re.compile(r"FAILED (\S+::\S+)")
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
