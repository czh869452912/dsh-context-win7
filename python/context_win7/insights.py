from collections import Counter, deque
import json

from dsh.core.session.current_surface import deriveEventMessage
from dsh.llm.token_estimate import estimate_tools_tokens
from dsh.llm.token_meter_current import estimate_message
from dsh.llm.token_projections_current import fold_usage, TOKEN_USAGE, usage_of


SHELL_TOOLS = {"bash", "pwsh", "powershell", "shell", "run_code"}
SURFACE_LABELS = {
    "system/message": "system",
    "developer/message": "injected",
    "user/message": "user",
    "assistant/message": "assistant",
    "tool/result": "toolResults",
}


def preview(event, version):
    kind, data = event["type"], event["data"]
    if kind in SURFACE_LABELS:
        message = deriveEventMessage(event, format_version=version)
        if message:
            return " ".join(block["text"][:240] for block in message["content"][:6]
                            if block["type"] == "text")[:480]
    if kind in ("tool/call", "tool/ptc-dispatch-start"):
        name = data.get("name", "")
        if name in SHELL_TOOLS:
            args = data.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    return name
            if isinstance(args, dict):
                command = args.get("command", args.get("code"))
                if isinstance(command, str):
                    return "{} · {}".format(name, command[:450])
        return name
    return ""


def summarize(observation, detail=True):
    events = observation.events
    version = observation.header.version
    usage_state = TOKEN_USAGE["init"](None, 0)
    surface = {}
    request_rows = deque(maxlen=60)
    recent = deque(maxlen=100)
    shell = deque(maxlen=60)
    tools = Counter()
    skills = Counter()
    daily = Counter()
    composition = Counter()
    counts = Counter()
    previous_header = {}
    starts = {}
    active_request = last_usage_day = None
    title = observation.header.id
    window = None
    cut = observation.inheritedEventCount
    for event in events:
        kind, data = event["type"], event["data"]
        seq, timestamp = event["seq"], event["time"]
        operation = event.get("surfaceOp")
        if detail and operation is not None:
            if operation != "append":
                first, last = operation["startSeq"], operation["endSeq"]
                retained = list(surface)
                first, last = retained.index(first), retained.index(last)
                # Keep replacement at the position of its first shadowed node.
                items = list(surface.items())
                surface = dict(items[:first] + [(seq, event)] + items[last + 1:])
            else:
                surface[seq] = event
        if kind == "request/header":
            previous_header = data["header"]
        if seq < cut:
            continue
        if kind == "session/title":
            title = data.get("title", title)
        elif kind == "request/context":
            window = data.get("contextWindow")
        elif kind == "step/start":
            starts[(data.get("turn"), data.get("step"))] = timestamp
        counts[kind] += 1
        key = (data.get("turn"), data.get("step"))
        request_time = starts.get(key, timestamp)
        if kind in ("assistant/message", "assistant/attempt", "llm/retry-started"):
            prior = usage_state
            usage_state = fold_usage(usage_state, event)
            delta = sum(usage_state["totals"].values()) - sum(prior["totals"].values())
            buckets = usage_of(event)
            if buckets is not None:
                day = int(request_time // 86400000)
                previous = prior["last"]
                if previous and (previous["turn"], previous["step"]) == key and last_usage_day != day:
                    daily[last_usage_day] -= sum(previous["buckets"].values())
                    daily[day] += sum(usage_state["last"]["buckets"].values())
                else:
                    daily[day] += delta
                last_usage_day = day
                if detail:
                    request = dict(seq=seq, time=request_time, step=key[1],
                                   model=previous_header.get("config", {}).get("model", ""),
                                   tokens=sum(usage_state["last"]["buckets"].values()))
                    if request_rows and active_request == key:
                        request_rows.pop()
                    request_rows.append(request)
                    active_request = key
            elif kind == "llm/retry-started":
                active_request = None
        if kind == "step/end":
            starts.pop(key, None)
        if kind in ("tool/call", "tool/ptc-dispatch-start"):
            name = data.get("name")
            if isinstance(name, str):
                tools[name] += 1
                args = data.get("arguments")
                if name == "skill" and isinstance(args, dict) and isinstance(args.get("name"), str):
                    skills[args["name"]] += 1
                if detail and name in SHELL_TOOLS:
                    shell.append(dict(seq=seq, time=timestamp, text=preview(event, version)))
        if detail:
            recent.append(dict(seq=seq, time=timestamp, type=kind, text=preview(event, version)))
    result = dict(title=title, events=len(events), usage=usage_state["totals"],
                  turns=counts["turn/start"], tools=sum(tools.values()),
                  lastActive=events[-1]["time"] if events else observation.header.createdAt)
    if detail:
        for event in surface.values():
            message = deriveEventMessage(event, format_version=version)
            if message:
                composition[SURFACE_LABELS.get(event["type"], "other")] += estimate_message(message)
        composition["toolDefinitions"] = estimate_tools_tokens(previous_header)
        result.update(composition=dict(composition), contextWindow=window,
                      timeline=list(request_rows), recent=list(reversed(recent)),
                      commands=list(reversed(shell)), toolCounts=tools.most_common(30),
                      skillCounts=skills.most_common(30))
    else:
        result.update(daily=dict(daily), toolCounts=dict(tools), skillCounts=dict(skills))
    return result
