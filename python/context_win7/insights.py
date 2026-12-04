"""Serve upstream timeline wire shapes from the captured session revision."""
from bisect import bisect_right
from collections import Counter

from .timeline import COUNT_KEYS, LIMIT, window


def bounded(value, fallback=LIMIT):
    return min(LIMIT, max(1, value)) if type(value) is int else fallback


FACT_PARTS = ("head", "series", "recent", "stats", "requests", "nodes", "events", "files", "commands", "spans")


def facts(timeline, body, price_book=None):
    wanted = body.get("parts")
    selected = dict.fromkeys(part for part in wanted if isinstance(part, str) and part in FACT_PARTS) \
        if isinstance(wanted, list) else {}
    sizes = body.get("window") if isinstance(body.get("window"), dict) else {}

    def tail(rows, field):
        return window(rows, bounded(sizes.get(field + "Tail")))

    values = {}
    requests = None
    for part in selected or FACT_PARTS:
        if part == "head":
            values[part] = timeline.head(price_book() if price_book and timeline.cost else None)
        elif part in ("series", "recent", "requests"):
            if requests is None:
                requests = tail(timeline.requests, "requests")
            values[part] = requests
            if part == "recent":
                result = []
                if requests:
                    index = bisect_right(timeline.event_seqs, requests[0]["seq"])
                    result = timeline.events[index:]
                values[part] = dict(requests=requests, events=result)
        elif part == "stats":
            values[part] = {key: timeline.stats[key] for key in ("sessionStats", "contextBreakdown", "tokenUsage")
                            if key in timeline.stats}
        elif part == "nodes":
            values[part] = timeline.surface(bounded(sizes.get("nodesTail")))
        elif part == "files":
            values[part] = dict(fileOps=tail(timeline.files, part))
        elif part == "commands":
            values[part] = dict(commands=tail(timeline.commands, part), commandStats=timeline.command_stats())
        else:
            values[part] = tail(getattr(timeline, part), part)
    result = dict(rev=timeline.rev, live=timeline.live, parts=values)
    if timeline.rev:
        result["asOfSeq"] = timeline.rev-1
    return result


def detail(timeline, body, book=None):
    head = timeline.head(book)
    if body.get("head") is True:
        return head
    return dict(timeline.surface(), rev=timeline.rev, head=head,
                requests=window(timeline.requests, LIMIT), events=window(timeline.events, LIMIT),
                fileOps=window(timeline.files, LIMIT), commands=window(timeline.commands, LIMIT),
                commandStats=timeline.command_stats(), spans=window(timeline.spans, LIMIT))


def history(timeline, body):
    part = body.get("part")
    sections = dict(requests=timeline.requests, events=timeline.events, milestones=timeline.events,
                    nodes=timeline.nodes, archive=timeline.archive, files=timeline.files, spans=timeline.spans)
    if part not in sections:
        raise ValueError("invalid history part")
    rows = sections[part]
    by_index = part in ("nodes", "archive", "files", "spans")
    if by_index:
        before = body.get("beforeIndex")
        end = min(before, len(rows)) if type(before) is int and before >= 0 else len(rows)
    else:
        rows = sorted(rows, key=lambda row: row["seq"])
        if part in ("events", "milestones"):
            rows = [dict(row, ord=index) for index, row in enumerate(rows)]
        before = body.get("beforeSeq")
        end = next((index for index, row in enumerate(rows) if row["seq"] >= before), len(rows)) if type(before) is int else len(rows)
    first = max(0, end - bounded(body.get("limit"), 64))
    while not by_index and 0 < first < end and rows[first-1]["seq"] == rows[first]["seq"]:
        first -= 1
    result = dict(rev=timeline.rev, live=timeline.live, part=part, rows=rows[first:end],
                  first=first, last=end-1, total=len(rows), atStart=first == 0, atEnd=end == len(rows))
    if first and first < end:
        result["beforeIndex" if by_index else "beforeSeq"] = first if by_index else rows[first]["seq"]
    return result


def commands(timeline, body):
    before = body.get("beforeSeq")
    rows = [row for row in timeline.commands if type(before) is not int or row["seq"] < before]
    size = bounded(body.get("limit"), 64)
    return dict(commands=window(rows, size), atStart=len(rows) <= size, total=len(timeline.commands))


def delta(timeline, body):
    def selected(seq):
        if seq is None:
            return timeline.nodes, timeline.headers[-1] if timeline.headers else None, timeline.systems[-1] if timeline.systems else None
        if type(seq) is not int or seq < 0:
            raise ValueError("invalid context revision")
        nodes = [node for node in timeline.nodes + timeline.archive
                 if node["seq"] < seq and node.get("gone", seq) >= seq]
        header = next((row for row in reversed(timeline.headers) if row["seq"] < seq), None)
        system = max((row for row in timeline.systems + timeline.system_archive
                      if row["seq"] < seq and row.get("gone", seq) >= seq),
                     key=lambda row: row["seq"], default=None)
        if system is not None and "gone" in system:
            system = {key: value for key, value in system.items() if key != "gone"}
        return sorted(nodes, key=lambda row: row["seq"]), header, system
    def totals(rows, field):
        result = Counter(dict.fromkeys(COUNT_KEYS, 0))
        for row in rows:
            result[row["cat"]] += row[field] if field else 1
        return result
    view, header, system = selected(body.get("seq"))
    base, prior_header, prior_system = selected(body["baseSeq"]) if body.get("baseSeq") is not None else ([], None, None)
    previous, current = {row["seq"] for row in base}, {row["seq"] for row in view}
    added = [row for row in view if row["seq"] not in previous]
    removed = [row for row in base if row["seq"] not in current]
    new_system = system if system != prior_system else None
    prev_tools = {row["name"]: row for row in prior_header["tools"]} if prior_header else {}
    tools = [row for row in header["tools"] if prev_tools.get(row["name"]) != row] if header else []
    counts, up, down = totals(added, None), totals(added, "tokens"), totals(removed, "tokens")
    removed_counts = totals(removed, None)
    counts.update(system=int(bool(new_system)), tools=len(tools))
    up.update(system=new_system["tokens"] if new_system else 0, tools=sum(row["tokens"] for row in tools))
    if new_system and prior_system:
        down.update(system=prior_system["tokens"])
        removed_counts.update(system=1)
    return dict(added=added, viewNodes=view if body.get("seq") is not None else [], viewHeader=header,
                viewSystem=system, system=new_system, tools=tools, header=header if header != prior_header else None,
                counts=dict(counts), tokens=dict(up), removedCounts=dict(removed_counts), tokenUp=dict(up),
                tokenDown=dict(down), items=sum(counts.values()), total=sum(up.values()))
