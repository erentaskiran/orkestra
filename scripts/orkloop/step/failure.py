"""The excerpt of a failed test run that a green round gets."""
import re


UNITTEST_HEAD = re.compile(r"(?:FAIL|ERROR): (\S+ \(.+\))\s*$")
PYTEST_FAILED = re.compile(r"FAILED (\S+::\S+)")
RULE = re.compile(r"(?:={10,}|-{10,})\s*$")


def failure_excerpt(text, block_lines=40, max_blocks=10, tail_lines=10):
    """(ids, excerpt) for the output of a test command (#182): ids are the failing tests named by unittest FAIL:/ERROR:
    headers and pytest FAILED lines, in order of appearance, once each. The excerpt holds the `failed: <files>`
    lines, each unittest block (header and traceback, cut at block_lines) up to max_blocks, the pytest FAILED and
    `E   ` lines, then the last tail_lines lines. With no ids and no `failed:` line it is the plain tail."""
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
    tail = "\n".join(lines[-tail_lines:] if tail_lines > 0 else [])
    if not ids and not failed:
        return ids, tail
    parts = list(failed)
    for block in blocks[:max_blocks]:
        parts.extend(block)
    if len(blocks) > max_blocks:
        parts.append(f"... ({len(blocks) - max_blocks} more failing blocks)")
    parts.extend(extra)
    return ids, "\n".join(parts + ["--- tail ---", tail])


def failure_text(what, rc, cmd, out):
    """The text of a failed command (#182): `<what> (exit <rc>):` and the failing test ids, `$ <cmd>`, the excerpt."""
    ids, excerpt = failure_excerpt(out)
    return f"{what} (exit {rc}):{' ' + ', '.join(ids) if ids else ''}\n$ {cmd}\n{excerpt}"
