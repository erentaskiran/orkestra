"""ork loop admission and budget (design §7.4, §13, §15; requirements Q5, B1-B4).

Standard library only. Every function is pure or touches only the paths it is given; the runner
wires them to ork.db and the config. `cfg` is a flat dict keyed by the config names of design §13
(`"admission.min_mem_gb"`, `"budget.daily_usd"`, ...); a missing, None or "unset" value means the
spec default (or "no limit" for the budget keys that default to unset).
"""
import glob
import os
import re
import shutil


GIB = 1024 ** 3
DEFAULTS = {
    "admission.min_mem_gb": 6.0,
    "admission.max_psi": 10.0,
    "admission.settle_s": 30.0,
    "admission.reserve_gb": 1.5,
    "admission.max_starts_per_tick": 1,
    "admission.min_disk_gb": 20.0,
    "admission.slice": "ork.slice",
    "admission.cpu_weight": 20,
    "budget.round_usd": 5.0,
}


def _val(cfg, key):
    """Config value for key: the default if absent or unset, None when unset has no default."""
    v = cfg.get(key)
    if v is None or (isinstance(v, str) and v.strip().lower() in ("", "unset")):
        return DEFAULTS.get(key)
    try:
        return float(v)
    except (TypeError, ValueError):
        return v


def min_free(cfg, key):
    """The least free GiB that admit() asks for under `admission.min_mem_gb` or `admission.min_disk_gb`."""
    return _val(cfg, key)


def read_meminfo(proc_root):
    """Parse <proc_root>/meminfo into {name: bytes} (design §7.4, requirement B2)."""
    out = {}
    with open(os.path.join(proc_root, "meminfo")) as f:
        for line in f:
            m = re.match(r"(\w+):\s+(\d+)(?:\s*(kB))?", line)
            if m:
                out[m.group(1)] = int(m.group(2)) * (1024 if m.group(3) else 1)
    return out


def read_psi(proc_root):
    """Return the `some avg10` of <proc_root>/pressure/memory (design §7.4, requirement B2)."""
    with open(os.path.join(proc_root, "pressure", "memory")) as f:
        for line in f:
            if line.startswith("some "):
                m = re.search(r"\bavg10=([0-9.]+)", line)
                if m:
                    return float(m.group(1))
    raise ValueError("no 'some avg10' line in pressure/memory")


def free_disk_gb(path):
    """Free GiB on the filesystem holding path (design §7.4, requirement B2)."""
    return shutil.disk_usage(path).free / GIB


def admit(*, mem_available_gb, psi, disk_gb, recent, cfg, starts_this_tick, post=False):
    """Decide whether a unit may start: (ok, reason) per design §7.4 and §15, requirements Q5, B2.

    recent: [{started_s_ago, reserve_gb}] for units already started; only those younger than
    admission.settle_s reserve memory. post=True is the post-step path: exempt from admission,
    max_starts_per_tick and parallel (Q5).
    """
    if post:
        return True, "post step: exempt from admission"
    max_starts = _val(cfg, "admission.max_starts_per_tick")
    if starts_this_tick >= max_starts:
        return False, f"starts: {starts_this_tick} already started this tick (max {max_starts})"
    settle = _val(cfg, "admission.settle_s")
    reserved = sum(float(u["reserve_gb"]) for u in recent if float(u["started_s_ago"]) < settle)
    free = mem_available_gb - reserved
    min_mem = _val(cfg, "admission.min_mem_gb")
    if free < min_mem:
        return False, (f"memory: {mem_available_gb:.2f} GB available - {reserved:.2f} GB reserved"
                       f" = {free:.2f} GB < min {min_mem:g} GB")
    max_psi = _val(cfg, "admission.max_psi")
    if psi > max_psi:
        return False, f"psi: memory some avg10 {psi:g} > max {max_psi:g}"
    min_disk = _val(cfg, "admission.min_disk_gb")
    if disk_gb < min_disk:
        return False, f"disk: {disk_gb:.2f} GB free < min {min_disk:g} GB; ork clean removes the worktrees of merged tasks"
    return True, "ok"


def reserve_for(kind, role, history, default_gb):
    """Reserve in GiB for a unit: the last recorded peak of its kind and role, else default_gb (design §7.4).

    history: [{kind, role, peak_bytes}] oldest first; entries without a positive peak_bytes are not records.
    """
    for h in reversed(history):
        peak = h.get("peak_bytes")
        if h.get("kind") == kind and h.get("role") == role and peak and peak > 0:
            return peak / GIB
    return float(default_gb)


def _read_int(path):
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return 0


def step_peak(unit_dir):
    """Peak bytes of a step: max of its own D/peak and every D/c<k>/peak (design §7.4); 0 if none readable."""
    paths = [os.path.join(unit_dir, "peak")]
    paths += [p for p in glob.glob(os.path.join(glob.escape(unit_dir), "c*", "peak"))
              if re.fullmatch(r"c\d+", os.path.basename(os.path.dirname(p)))]
    return max(_read_int(p) for p in paths)


def slice_limits(memtotal_bytes, cfg):
    """systemctl set-property args for the ork slice: MemoryMax and MemoryHigh at 90% of it (design §15, B3).

    admission.slice_max is unset (60% of MemTotal), "N%" of MemTotal, or a number of bytes.
    """
    smax = _val(cfg, "admission.slice_max")
    if smax is None:
        maximum = int(memtotal_bytes * 0.6)
    elif isinstance(smax, str) and smax.strip().endswith("%"):
        maximum = int(memtotal_bytes * float(smax.strip()[:-1]) / 100)
    else:
        maximum = int(smax)
    return ["set-property", str(_val(cfg, "admission.slice")),
            f"MemoryMax={maximum}", f"MemoryHigh={int(maximum * 0.9)}"]


SPAN_UNITS = {"h": 3600.0, "min": 60.0, "s": 1.0, "ms": 0.001, "us": 0.000001}


def span_seconds(text):
    """Seconds of a systemd time span ("1min 4s", "2.500000s", "500ms"); None for infinity or no span."""
    parts = re.findall(r"(\d+(?:\.\d+)?)(h|min|ms|us|s)\b", text or "")
    if not parts or re.sub(r"(\d+(?:\.\d+)?)(h|min|ms|us|s)\b|\s", "", text):
        return None
    return sum(float(n) * SPAN_UNITS[u] for n, u in parts)


def slice_cpu(shown, cfg):
    """The CPUWeight and CPUQuota assignments of the ork slice that differ from what `show` gave (design §15).

    admission.cpu_weight is a whole number; admission.cpus is unset (leave the quota), none (remove it) or
    a number of cores.
    """
    out = []
    weight = str(int(_val(cfg, "admission.cpu_weight")))
    if str(shown.get("CPUWeight", "")).strip() != weight:
        out.append(f"CPUWeight={weight}")
    cpus = _val(cfg, "admission.cpus")
    have = span_seconds(shown.get("CPUQuotaPerSecUSec", ""))
    if isinstance(cpus, str):
        if cpus.strip().lower() == "none" and have is not None:
            out.append("CPUQuota=")
    elif cpus is not None and (have is None or abs(have - cpus) > 0.001):
        out.append(f"CPUQuota={100 * cpus:g}%")
    return out


def budget_state(spend_rows, today, cfg):
    """Daily spend for `today` against budget.daily_usd/daily_tokens (design §13, requirement B1).

    spend_rows: [{day, usd, tokens}]. A limit is hit when spend >= limit; unset limits never hit.
    """
    usd = sum(float(r.get("usd") or 0) for r in spend_rows if r.get("day") == today)
    tokens = sum(int(r.get("tokens") or 0) for r in spend_rows if r.get("day") == today)
    lim_usd, lim_tok = _val(cfg, "budget.daily_usd"), _val(cfg, "budget.daily_tokens")
    usd_hit = lim_usd is not None and usd >= float(lim_usd)
    tokens_hit = lim_tok is not None and tokens >= int(lim_tok)
    return {"usd": usd, "tokens": tokens, "usd_hit": usd_hit, "tokens_hit": tokens_hit,
            "hit": usd_hit or tokens_hit}


def loop_usd_limit(cfg):
    """budget.loop_usd of a loop as a number, None without a cap; absent means 20, only "unset"/"none" disable it
    (design §3, B1)."""
    lim = cfg.get("budget.loop_usd")
    if isinstance(lim, str):
        if lim.strip().lower() in ("unset", "none"):
            return None
        if not lim.strip():
            lim = None
    return 20.0 if lim is None else float(lim)


def loop_budget_hit(loop_usd, cfg):
    """True when a loop's spend reached budget.loop_usd."""
    lim = loop_usd_limit(cfg)
    return lim is not None and float(loop_usd) >= lim


def charge(usage, cfg):
    """(usd, tokens) to record for a round; a round without usage is charged budget.round_usd (V-B1 c, B1)."""
    if usage is None:
        return float(_val(cfg, "budget.round_usd")), 0
    return float(usage.get("usd") or 0), int(usage.get("tokens") or 0)
