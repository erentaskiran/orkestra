#!/usr/bin/env python3
"""A stand-in for `systemctl --user` in ork loop SIM tests. Every call is logged to
$HOME/.fake/log/systemctl.jsonl. State: $HOME/.fake/units.json and $HOME/.fake/slices.json.

  show [-p K]... [--value] <unit|slice>   K=V lines (or values); a missing unit is
                                          ActiveState=inactive, LoadState=not-found; a name
                                          ending in .slice also shows CPUWeight=[not set] and
                                          CPUQuotaPerSecUSec=infinity under the stored values
  set-property <unit|slice> K=V...        updates slices.json, or a unit's props; on a slice
                                          CPUQuota=<p>% is stored as CPUQuotaPerSecUSec, the
                                          time span span() gives, and CPUQuota= as infinity
  stop <unit>...                          marks Result=signal, ActiveState=inactive, kills its pgid
  reset-failed [unit]                     removes failed units
  --version                               the version line of a systemd that knows OOMPolicy on scopes
  list-jobs [flags]                       one `<id> <unit> <type> <state>` line per job in
                                          $HOME/.fake/jobs.json (missing file = no jobs)
  daemon-reload                           reads the *.service files of $HOME/.config/systemd/user
                                          into loaded.json; show gives a unit's FragmentPath from
                                          there, or from $HOME/.fake/fragment when that file exists
  enable <service>                        marks Enabled; the unit file has to be there
  disable [--now] <service>...            removes Enabled; with --now also ActiveState=inactive
  start|restart <service>                 marks ActiveState=active with the text of the last
                                          daemon-reload as Text, and runs nothing; fails for a unit
                                          no reload has read, and while $HOME/.fake/fail-start exists"""
import os, sys, time
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakelib

MISSING = {"ActiveState": "inactive", "LoadState": "not-found", "Result": "success"}
SLICE = {"CPUWeight": "[not set]", "CPUQuotaPerSecUSec": "infinity"}


def span(percent):
    """The time span systemd shows for a CPUQuota of so many percent ("" is no quota)."""
    if not percent:
        return "infinity"
    us = round(float(percent.rstrip("%")) * 10_000)
    if us < 1_000_000:
        return f"{us / 1000:g}ms"
    minutes, rest = divmod(us, 60_000_000)
    s = f"{rest // 1_000_000}s" if rest % 1_000_000 == 0 else f"{rest / 1_000_000:.6f}s"
    return s if not minutes else f"{minutes}min" + (f" {s}" if rest else "")


def parse(a):
    props, flags, words = [], set(), []
    i = 0
    while i < len(a):
        x = a[i]
        if x in ("-p", "--property"):
            i += 1
            props += a[i].split(",") if i < len(a) else []
        elif x.startswith("--property="):
            props += x.split("=", 1)[1].split(",")
        elif x.startswith("-p") and not x.startswith("--"):
            props += x[2:].split(",")
        elif x.startswith("-"):
            flags.add(x)
        else:
            words.append(x)
        i += 1
    return props, flags, words


def resolve(units, name):
    if name not in units and name.endswith(".scope") and name[:-len(".scope")] in units:
        return name[:-len(".scope")]
    return name


def unit_dir():
    return os.path.join(os.environ["HOME"], ".config", "systemd", "user")


def fragment(name):
    try:
        with open(fakelib.path("fragment")) as f:
            return f.read().strip()
    except FileNotFoundError:
        return fakelib.load("loaded.json").get(name, {}).get("path", "")


def daemon_reload():
    found = {}
    if os.path.isdir(unit_dir()):
        for name in os.listdir(unit_dir()):
            if name.endswith(".service"):
                path = os.path.join(unit_dir(), name)
                with open(path, errors="surrogateescape") as f:
                    found[name] = {"path": path, "text": f.read()}
    with fakelib.state("loaded.json") as loaded:
        loaded.clear()
        loaded.update(found)
    return 0


def enable(name):
    if not os.path.isfile(os.path.join(unit_dir(), name)):
        print(f"Failed to enable unit: Unit file {name} does not exist.", file=sys.stderr)
        return 1
    with fakelib.state("units.json") as units:
        units.setdefault(name, {"ActiveState": "inactive", "Result": "success"})["Enabled"] = True
    return 0


def disable(names, now):
    with fakelib.state("units.json") as units:
        for name in names:
            u = units.setdefault(name, {"ActiveState": "inactive", "Result": "success"})
            u["Enabled"] = False
            if now:
                u["ActiveState"] = "inactive"
    return 0


def start(name):
    loaded = fakelib.load("loaded.json").get(name)
    if loaded is None:
        print(f"Failed to start {name}: Unit {name} not found.", file=sys.stderr)
        return 5
    failed = os.path.exists(fakelib.path("fail-start"))
    with fakelib.state("units.json") as units:
        u = units.setdefault(name, {})
        u.update(ActiveState="activating" if failed else "active", Result="exit-code" if failed else "success",
                 Text=loaded["text"])
    return 1 if failed else 0


def show(name, props, value):
    if name in fakelib.load("slices.json") or name.endswith(".slice"):
        d = dict(SLICE, **fakelib.load("slices.json").get(name, {}), LoadState="loaded")
    else:
        units = fakelib.load("units.json")
        u = units.get(resolve(units, name))
        d = MISSING if u is None else dict(
            {"ActiveState": u.get("ActiveState"), "Result": u.get("Result"), "LoadState": "loaded"},
            **u.get("props", {}))
        if name.endswith(".service") and fragment(name):
            d = dict(d, FragmentPath=fragment(name))
    for k in props or list(d):
        print(d.get(k, "") if value else f"{k}={d.get(k, '')}")
    return 0


def set_property(name, assigns):
    kv = dict(x.split("=", 1) for x in assigns)
    if name.endswith(".slice") or name in fakelib.load("slices.json"):
        if "CPUQuota" in kv:
            kv["CPUQuotaPerSecUSec"] = span(kv.pop("CPUQuota"))
        with fakelib.state("slices.json") as slices:
            slices.setdefault(name, {}).update(kv)
        return 0
    with fakelib.state("units.json") as units:
        key = resolve(units, name)
        if key not in units:
            print(f"Failed to set unit properties on {name}: Unit {name} not found.", file=sys.stderr)
            return 1
        units[key].setdefault("props", {}).update(kv)
    return 0


def stop(names):
    rc, kill = 0, []
    with fakelib.state("units.json") as units:
        for name in names:
            u = units.get(resolve(units, name))
            if u is None:
                print(f"Failed to stop {name}: Unit {name} not loaded.", file=sys.stderr)
                rc = 5
            elif u.get("ActiveState") == "active":
                u.update(ActiveState="inactive", Result="signal")
                kill.append(u.get("pgid"))
    for pgid in kill:
        fakelib.kill_tree(pgid)
        end = time.time() + 5
        while fakelib.tree(pgid) and time.time() < end:
            time.sleep(fakelib.POLL)
    return rc


def reset_failed(names):
    with fakelib.state("units.json") as units:
        for name in [n for n, u in units.items() if u.get("ActiveState") == "failed"]:
            if not names or name in names:
                del units[name]
    return 0


def list_jobs():
    for jid, j in fakelib.load("jobs.json").items():
        print(jid, j.get("unit", ""), j.get("type", ""), j.get("state", ""))
    return 0


def main(a):
    props, flags, words = parse(a)
    fakelib.log("systemctl", command=words[:1], args=words[1:], props=props)
    if "--version" in flags:
        print("systemd 259 (fake)")
        return 0
    if not words:
        return 1
    cmd, rest = words[0], words[1:]
    if cmd == "show":
        return max([show(n, props, "--value" in flags) for n in rest] or [0])
    if cmd == "set-property":
        return set_property(rest[0], rest[1:])
    if cmd == "stop":
        return stop(rest)
    if cmd == "reset-failed":
        return reset_failed(rest)
    if cmd == "list-jobs":
        return list_jobs()
    if cmd == "daemon-reload":
        return daemon_reload()
    if cmd == "enable" and len(rest) == 1 and rest[0].endswith(".service"):
        return enable(rest[0])
    if cmd == "disable" and rest and all(n.endswith(".service") for n in rest):
        return disable(rest, "--now" in flags)
    if cmd in ("start", "restart") and len(rest) == 1 and rest[0].endswith(".service"):
        return start(rest[0])
    print(f"fake systemctl: unsupported command {cmd}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
