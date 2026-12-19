"""Serve upstream timeline wire shapes from the captured session revision."""
from .timeline import COUNT_KEYS, LIMIT, window


WINDOWS = dict(requests="maxRequestSteps", nodes="maxNodes", events="maxEvents", files="maxFileOps",
               commands="maxCommands", spans="maxSpans")
PARTS = frozenset(WINDOWS).union(("head", "stats", "systemArchive", "series", "recent", "brief"))
PAGE_SIZES = dict(requests=400, events=400, milestones=400, nodes=200, archive=200, files=200, spans=1000)
AGENT_SOURCES = {"agent-message", "team-message", "subagent-settled", "session-reference"}


def bounded(value, fallback=LIMIT, maximum=LIMIT):
    return min(maximum, max(1, value)) if type(value) is int else fallback


def parts_of(body):
    wanted = body.get("parts")
    if isinstance(wanted, list):
        known = PARTS.intersection(name for name in wanted if isinstance(name, str))
        if known:
            return known
    return PARTS


def lower_bound(rows, seq):
    lo, hi = 0, len(rows)
    while lo < hi:
        mid = (lo + hi) // 2
        if rows[mid]["seq"] < seq:
            lo = mid + 1
        else:
            hi = mid
    return lo


def anchored(events, requests):
    if not events:
        return []
    result = []
    index = lower_bound(requests, events[0]["seq"] + 1)
    for source in events:
        event = dict(source)
        while index < len(requests) and requests[index]["seq"] <= event["seq"]:
            index += 1
        for at, turn, step in ((index, "turn", "step"), (index-1, "fromTurn", "fromStep")):
            if 0 <= at < len(requests):
                request = requests[at]
                if "turn" in request and "step" in request:
                    event[turn], event[step] = request["turn"], request["step"]
        result.append(event)
    return result


def brief_node(node):
    result = dict(seq=node["seq"], cat=node["cat"])
    skill = node.get("skill") if node["cat"] == "skill" else None
    tag = node.get("tool") or ("skill" if skill else node.get("skill") or node.get("name"))
    if not tag and node.get("calls"):
        tag = " › ".join(node["calls"])
    if tag:
        result["tag"] = tag
    text = skill or node.get("text")
    if text:
        result["text"] = text[:80]
    if node.get("form"):
        result["form"] = node["form"]
    if node.get("err"):
        result["err"] = True
    return result


def briefs(timeline, size):
    # Messages stay in sequence order even after they leave the active surface.
    # Scan only the requested tail, once, including its preceding boundary.
    requests, messages = timeline.requests, timeline.messages
    first = timeline.request_start(size)
    start = lower_bound(messages, requests[first-1]["seq"] + 1) if first else 0
    rows = []
    for index in range(first, len(requests)):
        request = requests[index]
        new_turn = index == 0 or requests[index-1].get("turn", 0) != request.get("turn", 0)
        row = dict(seq=request["seq"], inputs=[])
        end, opener = start, None
        while end < len(messages) and messages[end]["seq"] < request["seq"]:
            if new_turn and messages[end]["cat"] == "user":
                opener = messages[end]
            end += 1
        if opener is not None:
            row["opener"] = brief_node(opener)
        total = 0
        for at in range(start, end):
            node = messages[at]
            if node is opener or (index == 0 and opener and node["seq"] < opener["seq"]):
                continue
            if new_turn and node["cat"] == "assistant":
                row["inputs"].clear()
                total = 0
                break
            if total < 3:
                row["inputs"].append(brief_node(node))
            total += 1
        if total > 3:
            row["hiddenInputs"] = total - 3
        if end < len(messages) and messages[end]["seq"] == request["seq"]:
            if messages[end]["cat"] == "assistant":
                row["response"] = brief_node(messages[end])
            end += 1
        start = end
        rows.append(row)
    return rows


def facts(timeline, body, book=None):
    wanted = parts_of(body)
    sizes = body.get("window") if isinstance(body.get("window"), dict) else {}
    limits = {}
    for key, name in WINDOWS.items():
        cap = timeline.bounds[name]
        limits[key] = bounded(sizes.get(key+"Tail"), cap, cap)
    values = {}
    if "head" in wanted:
        values["head"] = timeline.head(book)
    if "stats" in wanted:
        values["stats"] = {key: timeline.stats[key] for key in ("sessionStats", "contextBreakdown", "tokenUsage")
                           if key in timeline.stats}
    if "systemArchive" in wanted:
        values["systemArchive"] = timeline.system_archive
    if "nodes" in wanted:
        values["nodes"] = timeline.surface(limits["nodes"])
    if "brief" in wanted:
        values["brief"] = briefs(timeline, limits["requests"])
    if wanted.intersection(("requests", "series", "recent")):
        requests = timeline.requests[timeline.request_start(limits["requests"]):]
        for key in ("requests", "series"):
            if key in wanted:
                values[key] = requests
        if "recent" in wanted:
            after = lower_bound(timeline.events, requests[0]["seq"] + 1) if requests else len(timeline.events)
            values["recent"] = dict(requests=requests, events=timeline.events[after:])
    if "events" in wanted:
        values["events"] = anchored(window(timeline.events, limits["events"]), timeline.requests)
    if "spans" in wanted:
        values["spans"] = window(timeline.spans, limits["spans"])
    for part, field, rows in (("files", "fileOps", timeline.files), ("commands", "commands", timeline.commands)):
        if part not in wanted:
            continue
        size = limits[part]
        section = values[part] = {field: window(rows, size)}
        if len(rows) > size:
            section[field + "Floor"] = rows[-size-1]["seq"]
        if part == "commands" and timeline.has_command_stats:
            section["commandStats"] = timeline.command_stats()
    result = dict(rev=timeline.rev, live=timeline.live, parts=values)
    if timeline.next_seq:
        result["asOfSeq"] = timeline.next_seq-1
    return result


def detail(timeline, body, book=None):
    result = dict(rev=timeline.rev, head=timeline.head(book))
    if body.get("head") is True:
        return result
    parts = facts(timeline, dict(parts=list(WINDOWS) + ["systemArchive"]))["parts"]
    if not parts["systemArchive"]:
        del parts["systemArchive"]
    for name in ("nodes", "files", "commands"):
        result.update(parts.pop(name))
    result.update(parts)
    return result


def milestone(row):
    if row["kind"] != "inject":
        return row["kind"] in ("compaction", "prune", "model", "agent", "goal-create", "goal-complete",
                               "todo-add", "todo-done", "ask", "team-task-create", "team-task-complete", "cua")
    return row.get("sub") == "skill" or bool(row.get("agent")) or row.get("name") in AGENT_SOURCES


def history(timeline, body):
    part = body.get("part")
    if part not in PAGE_SIZES:
        raise ValueError("invalid history part")
    by_index = part in ("nodes", "archive", "files", "spans")
    if part == "milestones":
        rows = [dict(row, ord=index) for index, row in enumerate(timeline.events) if milestone(row)]
    else:
        rows = getattr(timeline, part)
    before = body.get("beforeIndex" if by_index else "beforeSeq")
    end = len(rows)
    if type(before) is int and before >= 0:
        end = min(before, len(rows)) if by_index else lower_bound(rows, before)
    first = max(0, end - bounded(body.get("limit"), PAGE_SIZES[part]))
    while not by_index and 0 < first < end and rows[first-1]["seq"] == rows[first]["seq"]:
        first -= 1
    page = rows[first:end]
    if part in ("events", "milestones"):
        page = anchored(page, timeline.requests)
        if part == "events":
            for index, row in enumerate(page, first):
                row["ord"] = index
    result = dict(rev=timeline.rev, live=timeline.live, part=part, rows=page,
                  first=first, last=end-1, total=len(rows), atStart=first == 0, atEnd=end == len(rows))
    if first and first < end:
        result["beforeIndex" if by_index else "beforeSeq"] = first if by_index else rows[first]["seq"]
    return result


def commands(timeline, body):
    before = body.get("beforeSeq")
    if before is not None and (type(before) is not int or before < 0):
        raise ValueError("beforeSeq must be a non-negative number")
    rows = sorted(timeline.commands, key=lambda row: row["seq"])
    end = lower_bound(rows, before) if before is not None else len(rows)
    size = bounded(body.get("limit"), 400)
    return dict(commands=rows[max(0, end-size):end], atStart=end <= size, total=len(rows))


def assemble(timeline, seq):
    if seq is not None and (type(seq) is not int or seq < 0):
        raise ValueError("invalid context revision")

    def pick(active, archive):
        if seq is None:
            return list(active)
        return [row for group in (active, archive) for row in group
                if row["seq"] < seq and ("gone" not in row or row["gone"] > seq)]

    nodes = pick(timeline.nodes, timeline.archive)
    nodes.sort(key=lambda row: row["seq"])
    systems = pick(timeline.systems, timeline.system_archive)
    systems.sort(key=lambda row: (row.get("position", row["seq"]), row["seq"]))
    header = next((row for row in reversed(timeline.headers) if seq is None or row["seq"] < seq), None)
    return nodes, header, systems


def system_summary(systems):
    anchor = next((row for row in reversed(systems) if row["tokens"] > 0), None)
    if anchor is not None:
        return dict(seq=anchor["seq"], time=anchor["time"], tokens=sum(row["tokens"] for row in systems))


def listed(systems):
    return [row for row in systems if row["tokens"] or any(row.get(key) for key in
            ("reset", "complete", "rebuilt", "sections"))]


def delta(timeline, body):
    view, header, systems = assemble(timeline, body.get("seq"))
    base, previous, old_systems = (assemble(timeline, body["baseSeq"]) if body.get("baseSeq") is not None
                                   else ([], None, []))
    counts, tokens, removed, up, down = (dict.fromkeys(COUNT_KEYS, 0) for _ in range(5))

    def changes(rows, old, category=None, key="seq"):
        pending = {row[key]: row for row in old}
        additions = []
        for row in rows:
            cat = category or row["cat"]
            before = pending.pop(row[key], None)
            if before is None:
                additions.append(row)
                counts[cat] += 1
                tokens[cat] += row["tokens"]
                up[cat] += row["tokens"]
            else:
                change = row["tokens"] - before["tokens"]
                up[cat] += max(0, change)
                down[cat] += max(0, -change)
        for row in pending.values():
            cat = category or row["cat"]
            removed[cat] += 1
            down[cat] += row["tokens"]
        return additions, list(pending.values())

    added, _ = changes(view, base)
    new_systems, removed_systems = changes(listed(systems), listed(old_systems), "system")
    tools, _ = changes(header["tools"] if header else [], previous["tools"] if previous else [], "tools", "name")
    return dict(added=added, viewNodes=view if body.get("seq") is not None else [], viewHeader=header,
                viewSystems=systems, viewSystem=system_summary(systems), system=system_summary(new_systems),
                systems=new_systems, removedSystems=removed_systems, tools=tools,
                header=dict(header, tools=tools) if tools else None, counts=counts, tokens=tokens,
                removedCounts=removed, tokenUp=up, tokenDown=down, items=sum(counts.values()), total=sum(tokens.values()))
