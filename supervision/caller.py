"""How the guard's events are judged by whoever runs a worker under it, and the limits that the guard has to keep.

guard.py doesn't use this file. The tests hold the guard against it.
"""

MAX_STOP = 10**9  # ns from a trip until the worker is gone. After the death of its guard it has MAX_GAP
MAX_WAIT = 60  # s after which a guard has to stop a worker by itself, its grace included
MAX_GAP = 500 * 10**6  # ns between two rows
STOPS = [97, 111, 70, 70]
STOP_BOTH = 207

# What guard.py prints, one object for each line. t is CLOCK_BOOTTIME. `reading` is what a guard has to add that acts on
# telemetry
EVENTS = {
    "armed": {"limit": float, "grace": float}, "started": {}, "launched": {"command": list}, "stopping": {"reading": list},
    "stopped": {"exit": int, "forced": bool, "left": bool}, "released": {},
}


def shape(value, spec, place=""):
    """Yield every place where value is not exactly what spec describes. Never repeats input text."""
    if type(spec) is not dict:
        if type(value) is not spec:
            yield f"{place}: missing or malformed"
    elif type(value) is not dict:
        yield f"{place or 'record'}: missing or malformed"
    elif any(type(key) is not str or key not in spec for key in value):
        yield f"{place or 'record'}: unknown field"
    else:
        for key in spec:
            yield from shape(value.get(key), spec[key], f"{place}.{key}" if place else key)


def told(events, *names):
    """The guard's events by name if they are complete and in order. None if not."""
    said = {}
    for event in events:
        name = event.get("event") if type(event) is dict else None
        if type(name) is not str or name not in EVENTS or name in said or any(shape(event, EVENTS[name] | {"event": str, "t": int})):
            return None
        said[name] = event
    if said.keys() != {"started", *names}:  # guard and keeper write at once, so `started` has no fixed place
        return None
    times = [said[name]["t"] for name in names]
    right = times == sorted(times) and said["started"]["t"] >= times[0]
    if "released" in said:
        right &= said["started"]["t"] <= said["released"]["t"]
    command, limit, grace = said["launched"]["command"], said["armed"]["limit"], said["armed"]["grace"]
    if not command or not all(type(word) is str for word in command) or not command[0].startswith("/"):
        return None
    if not (0 < limit and 0 <= grace < MAX_WAIT - limit):
        return None
    return said if right else None


def reading(row):
    """[time, watts 0, watts 1, degrees 0, degrees 1], every value one that a sensor can give."""
    return (type(row) is list and len(row) == 5 and type(row[0]) is int
            and all(type(value) in (int, float) and 1 <= value < 1000 for value in row[1:]))


def at_stop(row):
    """Whether a reading has reached a stop condition."""
    return any(value >= stop for value, stop in zip(row[1:], STOPS)) or row[1] + row[2] >= STOP_BOTH
