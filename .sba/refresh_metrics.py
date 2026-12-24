"""仅传递固定业务阶段、毫秒和已核实的执行分支，不传递私有日志。"""
from contextlib import contextmanager
from contextvars import ContextVar
import re
import time


PHASES = {"GENERATION_COLLECT": "collect", "GENERATION_REGISTRY": "collect",
          "GENERATION_OUTPUTS": "subscriptions", "GENERATION_CONVERSION": "subscriptions",
          "GENERATION_VALIDATION": "subscriptions", "AUDIT": "audit", "CANDIDATE": "r2",
          "PROMOTION": "r2", "SYNC": "misub", "REUSE": "live-check"}
TIMERS = (*dict.fromkeys(PHASES.values()), "nodes")
EVENTS = ("reused", "r2-reconciled", "misub-reconciled", "commit-reconciled")
PREFIX = "EASYPROXY_SBA_METRICS "
_active = ContextVar("refresh_metrics", default=None)


@contextmanager
def collecting():
    values = {}
    token = _active.set(values)
    try:
        yield values
    finally:
        _active.reset(token)


def recorded(event):
    if event not in EVENTS:
        raise ValueError("EASYPROXY_SBA_METRICS_REJECTED")
    if (values := _active.get()) is not None:
        values[event] = True


def node_duration(ns):
    if (values := _active.get()) is not None:
        if type(ns) is not int or not 0 <= ns <= 1500_000_000_000:
            raise ValueError("EASYPROXY_SBA_METRICS_REJECTED")
        values["nodes"] = ns


@contextmanager
def timed(stage):
    values, key = _active.get(), PHASES.get(stage)
    if values is None or key is None:
        yield
        return
    start = time.monotonic_ns()
    try:
        yield
    finally:
        elapsed = time.monotonic_ns() - start
        if key == "audit":
            elapsed -= values.get("nodes", 0)
        if elapsed >= 0:
            values[key] = values.get(key, 0) + elapsed


def durations(values):
    return {"refresh-" + key: values[key] // 1_000_000 for key in TIMERS if key in values}


def line(values):
    fields = [f"{name}={ms}" for name, ms in durations(values).items()]
    fields.extend(f"refresh-{key}=1" for key in EVENTS if values.get(key) is True)
    return PREFIX + " ".join(fields)


def write_metrics(output, values):
    # Never turn a confirmed commit into a retry because telemetry was unavailable.
    try:
        with (output / "refresh.metrics").open("x", encoding="ascii") as stream:
            stream.write(line(values))
    except OSError:
        print("EASYPROXY_SBA_METRICS_UNAVAILABLE")


def relay_file(output):
    path = output / "refresh.metrics"
    try:
        if not path.is_file() or path.is_symlink() or path.resolve() != path:
            return  # older approved source, or preparation did not reach collection
        with path.open("rb") as stream:
            raw = stream.read(513)
        if len(raw) <= 512 and raw.isascii():
            relay([raw.decode("ascii")])
    except OSError:
        print("EASYPROXY_SBA_METRICS_UNAVAILABLE")


def relay(lines):
    candidates = [text for text in lines if text.startswith(PREFIX)]
    if len(candidates) != 1:
        return
    values = {}
    for field in candidates[0][len(PREFIX):].split(" "):
        match = re.fullmatch(r"refresh-([a-z0-9-]+)=([0-9]{1,7})", field)
        if not match or match[1] in values:
            return
        name, amount = match[1], int(match[2])
        if name in TIMERS and amount <= 3600000:
            values[name] = amount * 1_000_000
        elif name in EVENTS and amount == 1:
            values[name] = True
        else:
            return
    print(line(values))
