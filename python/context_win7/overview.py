"""Overview query responses for the original dsh-context browser."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import hashlib
import json

from .timeline import COUNT_KEYS, day_key
from .pricing import cost_read


def date_span(key):
    try:
        at = datetime.strptime(key, "%Y-%m-%d")
        return int(at.timestamp()*1000), int((at+timedelta(days=1)).timestamp()*1000)-1
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def coverage(total, issues):
    return dict(complete=True, remaining=0, failed=len(issues), running=False, total=total,
                covered=total-len(issues), unsupported=0, unreadable=len(issues), unreadableSessions=issues)


def group_of(row):
    return row.get("group", "__ungrouped__")


def in_window(value, start, end):
    return value >= start and (end is None or value <= end)


def time_window(scope, now):
    selected = date_span(scope.get("day"))
    if selected:
        return selected
    calendar = scope.get("calendar")
    if isinstance(calendar, dict):
        first, last = date_span(calendar.get("from")), date_span(calendar.get("to"))
        if first and last:
            return min(first[0], last[0]), max(first[1], last[1])
    value = scope.get("range")
    if isinstance(value, dict):
        start, end = value.get("start"), value.get("end")
        if type(start) is int and type(end) is int and all(0 <= v < 253402214400000 for v in (start, end)):
            return min(start, end), max(start, end)
    days_back = {"today": 0, "7d": 6}.get(value, 29) if isinstance(value, str) else 29
    local_day = datetime.fromtimestamp(now / 1000).date() - timedelta(days=days_back)
    return date_span(local_day.isoformat())[0], None


def sum_usage(days):
    usage = Counter()
    for value in days.values():
        usage.update(value["usage"])
    return usage


def token_parts(values):
    return [dict(key=key, value=values[key]) for key in COUNT_KEYS if values[key]]


def family_days(root, children):
    queue, seen, result = [root], set(), {}
    for timeline in queue:
        identity = timeline.header.id
        if identity in seen:
            continue
        seen.add(identity)
        queue.extend(children[identity])
        for key, source in timeline.activity.items():
            day = result.setdefault(key, dict(usage=Counter(), costs=[], turns=0, requests=0, toolCalls=0,
                                              toolsMs=0, wallMs=0, skills=Counter(), tools=Counter(), cmds=Counter()))
            for field in ("usage", "skills", "tools", "cmds"):
                day[field].update(source[field])
            for field in ("turns", "requests", "toolCalls", "toolsMs", "wallMs"):
                day[field] += source.get(field, 0)
            if source["cost"]:
                day["costs"].append(source["cost"])
    return result


def overview(body, timelines, archived_ids, groups, now, issues, book=None, descendants=None):
    part = body["part"]
    scope = body.get("scope") if isinstance(body.get("scope"), dict) else {}
    start, end = time_window(scope, now)
    start_day, end_day = day_key(start), day_key(end) if end is not None else None
    query = str(scope.get("query", ""))[:500].strip().casefold()
    include_group = scope.get("group")
    include_status = scope.get("coverage", "all")
    pick = body.get("pick") if isinstance(body.get("pick"), dict) else {}
    pick_field, pick_name = pick.get("field"), pick.get("name")
    scoped, matches = [], []
    calendar = {}
    usage_total, composition = Counter(), Counter()
    turn_total = 0
    children = defaultdict(list)
    for child in descendants or ():
        children[child.header.parentSession].append(child)
    for timeline in timelines:
        session_id = timeline.header.id
        archived = session_id in archived_ids
        if include_status in ("active", "archived") and archived != (include_status == "archived"):
            continue
        activity = family_days(timeline, children)
        if part == "days":
            for key, data in activity.items():
                tokens = sum(data["usage"].values())
                if not data["requests"] and not tokens:
                    continue
                value = calendar.setdefault(key, dict(key=key, tokens=0, sessions=0, costUsd=None))
                value["tokens"] += tokens
                value["sessions"] += 1
                usd = cost_read(book, *data["costs"])["usd"]
                if usd is not None:
                    value["costUsd"] = (value["costUsd"] or 0) + usd
            continue
        days = {key: data for key, data in activity.items()
                if key >= start_day and (end_day is None or key <= end_day)}
        if not days and not in_window(timeline.updated, start, end):
            continue
        usage = sum_usage(days)
        current = timeline.current()
        cost = cost_read(book, *(ledger for day in days.values() for ledger in day["costs"]))
        total_cost = cost_read(book, *(ledger for day in activity.values() for ledger in day["costs"]))
        row = dict(id=session_id, title=timeline.title, updatedAt=timeline.updated,
                   running=False, archived=archived, tokens=sum(sum(d["usage"].values()) for d in activity.values()),
                   turns=len(timeline.turns), steps=len(timeline.requests),
                   parts=token_parts(current), total=current["total"], costUsd=total_cost["usd"],
                   createdDay=min(activity) if activity else day_key(timeline.header.createdAt), lastUser=timeline.last_user)
        if timeline.header.cwd:
            row["cwd"] = timeline.header.cwd
        if session_id in groups:
            row["group"] = groups[session_id]
        for key, value in (("contextWindow", timeline.context_window), ("maxOutputTokens", timeline.output_limit),
                           ("model", timeline.config.get("model"))):
            if value is not None:
                row[key] = value
        scoped.append(row)
        if include_group is not None and group_of(row) != include_group:
            continue
        if query and query not in " ".join((row["title"], row.get("cwd", ""), timeline.last_user)).casefold():
            continue
        if pick_field in ("skills", "tools", "cmds") and isinstance(pick_name, str):
            if not any(day[pick_field][pick_name] for day in days.values()):
                continue
        matches.append((row, days, cost))
        usage_total.update(usage)
        turn_total += sum(day["turns"] for day in days.values())
        composition.update(current)
    group_counts = Counter(group_of(row) for row in scoped)
    response = dict(pricingReady=bool(book))
    if part == "summary":
        denominator = sum(usage_total[key] for key in ("input", "cacheRead", "cacheWrite"))
        costs = [cost["usd"] for _, _, cost in matches if cost["usd"] is not None]
        window_timing = {name: sum(day[key] for _, days, _ in matches for day in days.values()) for name, key in
                         (("calls", "requests"), ("toolCalls", "toolCalls"), ("toolsMs", "toolsMs"), ("wallMs", "wallMs"))}
        response["summary"] = dict(sessions=len(matches), sessionsTotal=len(timelines),
            sessionsArchived=sum(t.header.id in archived_ids for t in timelines),
            archivedScoped=sum(row["archived"] for row in scoped), tokens=sum(usage_total.values()),
            turns=turn_total, costUsd=sum(costs) if costs else None,
            costSessions=sum(bool(cost.get("faces")) and not cost.get("misses") for _, _, cost in matches),
            usageSessions=sum(any(day["costs"] for day in days.values()) for _, days, _ in matches),
            cacheHit="{:.1f}".format(100*usage_total["cacheRead"]/denominator) if denominator else None,
            tokenParts=token_parts(composition) or None, timing=None,
            windowTiming=window_timing,
            window=dict(start=start, end=end, **{"from": start_day, "to": end_day or day_key(now)}),
            coverage=coverage(len(timelines)+len(issues), issues))
    elif part == "page":
        sort = body.get("sort")
        key = "tokens" if sort == "tokens" else "total" if sort == "context" else "updatedAt"
        ordered = sorted((row for row, _, _ in matches), key=lambda row: (row[key], row["updatedAt"], row["id"]), reverse=True)
        count = max(1, (len(ordered)+11)//12)
        page = body.get("page")
        index = min(max(page, 0), count-1) if type(page) is int else 0
        response["page"] = dict(items=ordered[index*12:index*12+12], index=index, count=count,
            total=len(ordered), scopeTotal=len(scoped), groups=[dict(key=k, count=v) for k,v in group_counts.items()])
    elif part == "days":
        response["days"] = [calendar[key] for key in sorted(calendar)]
        response["today"] = day_key(now)
    elif part == "tally":
        field = body.get("tally")
        field = field if field in ("skills", "tools", "cmds") else "skills"
        stats = {}
        for _, days, _ in matches:
            seen = set()
            for day, data in days.items():
                for name, count in data[field].items():
                    row = stats.setdefault(name, dict(name=name, n=0, sessions=0, last=0))
                    row["n"] += count
                    row["last"] = max(row["last"], date_span(day)[0])
                    if name not in seen:
                        row["sessions"] += 1
                        seen.add(name)
        response["tally"] = dict(field=field, stats=sorted(stats.values(), key=lambda row: (-row["n"], row["name"]))[:100])
    else:
        projects = {}
        for row, _, _ in matches:
            key = group_of(row)
            project = projects.setdefault(key, dict(key=key, tokens=0, sessions=0))
            project["tokens"] += row["tokens"]
            project["sessions"] += 1
        response["projects"] = sorted(projects.values(), key=lambda row: -row["tokens"])
    revision = hashlib.sha256(json.dumps(response, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()
    if body.get("revision") == revision:
        return dict(revision=revision, unchanged=True)
    return dict(response, revision=revision)
