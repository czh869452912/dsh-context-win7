"""Overview query responses for the original dsh-context browser."""
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, datetime, timedelta
import hashlib
import json

from .metering import TOKEN_KEYS, empty_timing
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
    days_back = 0 if value == "today" else 6 if value == "7d" else 29
    first = date.fromisoformat(day_key(now)) - timedelta(days=days_back)
    return date_span(first.isoformat())[0], None


class OverviewRow:
    """An immutable cut for overview readers. Never retain an entire conversation."""
    def __init__(self, timeline):
        self.header = timeline.header
        self.next_seq = timeline.next_seq
        self.config = {"model": timeline.config.get("model")}
        self.title, self.updated, self.blank = timeline.title, timeline.updated, timeline.blank
        self.running, self.last_user = timeline.running, timeline.last_user
        self.step_count, self.turn_count = timeline.step_count, timeline.turn_count
        self.context_window, self.output_limit = timeline.context_window, timeline.output_limit
        self.activity = deepcopy(timeline.activity) if timeline.live else timeline.activity
        self.cost = deepcopy(timeline.cost) if timeline.live else timeline.cost
        self.generated = dict(timeline.generated)
        self.timing = dict(timeline.timing)
        self._current = timeline.current()

    def current(self):
        return self._current

    def snapshot(self, book):
        head = dict(ok=True, current=self.current(), counts=dict(turns=self.turn_count, steps=self.step_count))
        if self.last_user:
            head["lastUser"] = self.last_user
        if self.context_window:
            head["contextWindow"] = self.context_window
        if self.cost:
            head["cost"] = self.cost
            price = cost_read(book, self.cost)
            head["costRead"] = dict(usd=price.get("usd"), ready=price["ready"])
        if any(self.timing.values()):
            head["timing"] = self.timing
        for key, field in (("reasoning", "generatedReasoning"), ("answers", "generatedAnswerTokens"),
                           ("calls", "generatedCallTokens")):
            if self.generated.get(key):
                head[field] = self.generated[key]
        return dict(contextTimeline=head, contextActivity=activity_view(self.activity))


def activity_view(activity):
    days = {}
    for key in sorted(activity)[-400:]:
        source = activity[key]
        row = days[key] = dict(tokens=sum(source["usage"].values()), requests=source["requests"])
        if source["turns"]:
            row["turns"] = source["turns"]
        if source["cost"]:
            row["cost"] = deepcopy(source["cost"])
        for field in ("wallMs", "toolsMs", "toolCalls"):
            if source["timing"].get(field):
                row[field] = source["timing"][field]
        for group, cap in (("skills", 100), ("tools", 64), ("cmds", 64)):
            if source[group]:
                row[group] = {name: dict(n=count, last=source["last"].get((group, name), 0))
                              for name, count in source[group].most_common(cap)}
    return dict(days=days)


def token_parts(values, keys=COUNT_KEYS):
    return [dict(key=key, value=values[key]) for key in keys if values.get(key, 0) > 0]


def series_of(first, last, calendar, book):
    """Zero-fill short date ranges. Large ranges have at most eight buckets."""
    start = date.fromisoformat(first)
    count = (date.fromisoformat(last) - start).days + 1
    width = 1 if count <= 31 else (count + 7) // 8
    buckets = []
    costs = []
    for offset in range(0, count, width):
        left = start + timedelta(days=offset)
        right = start + timedelta(days=min(count, offset+width)-1)
        buckets.append({"from": left.isoformat(), "to": right.isoformat(), "tokens": 0, "costUsd": None})
        costs.append([])
    for key, day in calendar.items():
        offset = (date.fromisoformat(key) - start).days
        if 0 <= offset < count:
            buckets[offset//width]["tokens"] += day["tokens"]
            costs[offset//width].extend(day["costs"])
    for bucket, ledgers in zip(buckets, costs):
        if ledgers:
            bucket["costUsd"] = cost_read(book, *ledgers)["usd"]
    return buckets


def family_days(root, children):
    queue, seen, result = [root], set(), {}
    for timeline in queue:
        identity = timeline.header.id
        if identity in seen:
            continue
        seen.add(identity)
        queue.extend(children[identity])
        for key, source in timeline.activity.items():
            day = result.setdefault(key, dict(usage=Counter(), costs=[], turns=0, requests=0,
                                              timing=Counter(), parts=Counter(), last={},
                                              skills=Counter(), tools=Counter(), cmds=Counter()))
            for field in ("usage", "skills", "tools", "cmds", "timing", "parts"):
                day[field].update(source[field])
            for field in ("turns", "requests"):
                day[field] += source.get(field, 0)
            for name, stamp in source["last"].items():
                day["last"][name] = max(day["last"].get(name, 0), stamp)
            if source["cost"]:
                day["costs"].append(source["cost"])
    return result


def overview(body, timelines, archived_ids, groups, now, issues, book=None, descendants=None):
    part = body["part"]
    # Calendar, projects and tallies are corpus-wide. Card filters only affect
    # the page. The KPI bar follows the date controls independently.
    scope = body.get("scope") if part in ("summary", "page") and isinstance(body.get("scope"), dict) else {}
    start, end = time_window(scope, now)
    start_day, end_day = day_key(start), day_key(end) if end is not None else None
    filters = scope if part == "page" else {}
    query = str(filters.get("query", ""))[:500].strip().casefold()
    include_group = filters.get("group") or None
    include_status = filters.get("coverage", "all")
    pick = body.get("pick") if part == "page" and isinstance(body.get("pick"), dict) else {}
    pick_field, pick_name = pick.get("field"), pick.get("name")
    scoped, matches = [], []
    calendar = {}
    usage_total, composition = Counter(), Counter()
    turn_total, timing = 0, Counter()
    children = defaultdict(list)
    for child in descendants or ():
        if not child.blank:
            children[child.header.parentSession].append(child)
    for timeline in timelines:
        if timeline.blank:
            continue
        session_id = timeline.header.id
        archived = session_id in archived_ids
        if include_status in ("active", "archived") and archived != (include_status == "archived"):
            continue
        activity = family_days(timeline, children)
        days = activity
        if part in ("summary", "page"):
            days = {key: data for key, data in activity.items()
                    if key >= start_day and (end_day is None or key <= end_day)}
            if not days and not in_window(timeline.updated, start, end):
                continue
            if scope.get("day") and not any(d["requests"] or sum(d["usage"].values()) for d in days.values()):
                continue
        if part in ("days", "summary"):
            for key, data in days.items():
                if not data["requests"] and not sum(data["usage"].values()):
                    continue
                value = calendar.setdefault(key, dict(key=key, tokens=0, sessions=0, costs=[]))
                value["tokens"] += sum(data["usage"].values())
                value["sessions"] += 1
                value["costs"].extend(data["costs"])
        if part == "days":
            continue
        row = dict(id=session_id, archived=archived)
        if session_id in groups:
            row["group"] = groups[session_id]
        if part == "summary":
            cost = cost_read(book, *(ledger for day in days.values() for ledger in day["costs"]))
            for data in days.values():
                composition.update(data["parts"])
                timing.update(data["timing"])
                turn_total += data["turns"]
                usage_total.update(data["usage"])
            matches.append((row, days, cost))
            continue
        row["tokens"] = sum(sum(d["usage"].values()) for d in activity.values())
        if part != "page":
            matches.append((row, days, None))
            continue
        current = timeline.current()
        row.update(title=timeline.title, updatedAt=timeline.updated, running=timeline.running,
                   turns=timeline.turn_count, steps=timeline.step_count,
                   parts=token_parts(current), total=current["total"])
        if activity:
            row["createdDay"] = min(activity)
        if timeline.last_user:
            row["lastUser"] = timeline.last_user
        if timeline.header.cwd:
            row["cwd"] = timeline.header.cwd
        for key, value in (("contextWindow", timeline.context_window), ("maxOutputTokens", timeline.output_limit),
                           ("model", timeline.config.get("model"))):
            if value is not None:
                row[key] = value
        if query and query not in " ".join((row["title"], row.get("cwd", ""), timeline.last_user)).casefold():
            continue
        scoped.append(row)
        if include_group is not None and group_of(row) != include_group:
            continue
        if pick_field in ("skills", "tools", "cmds") and isinstance(pick_name, str):
            if not any(day[pick_field][pick_name] for day in days.values()):
                continue
        row["costUsd"] = cost_read(book, *(ledger for day in activity.values() for ledger in day["costs"]))["usd"]
        matches.append((row, days, None))
    group_counts = Counter(group_of(row) for row in scoped)
    response = dict(pricingReady=bool(book))
    if part == "summary":
        denominator = sum(usage_total[key] for key in ("input", "cacheRead", "cacheWrite"))
        costs = [cost["usd"] for _, _, cost in matches if cost["usd"] is not None]
        window_timing = dict(calls=timing["calls"], toolCalls=timing["toolCalls"], toolsMs=timing["toolBusyMs"],
                             activeMs=max(0, timing["wallMs"]-timing["idleMs"]))
        archived_count = sum(row["archived"] for row, _, _ in matches)
        stop_day = end_day or day_key(now)
        scaled = int(usage_total["cacheRead"] * 10000 // denominator) if denominator else None
        response["summary"] = dict(sessions=len(matches), sessionsTotal=sum(not row.blank for row in timelines),
            sessionsArchived=archived_count, archivedScoped=archived_count, tokens=sum(usage_total.values()),
            turns=turn_total, costUsd=sum(costs) if costs else None,
            costSessions=sum(bool(cost.get("faces")) and not cost.get("misses") for _, _, cost in matches),
            usageSessions=sum(any(day["costs"] for day in days.values()) for _, days, _ in matches),
            cacheHit="{}.{:02d}".format(*divmod(scaled, 100)) if scaled is not None else None,
            tokenParts=token_parts(composition, TOKEN_KEYS) or None,
            timing=dict(empty_timing(), tools={}, **timing) if timing else None,
            windowTiming=window_timing, series=series_of(start_day, stop_day, calendar, book),
            window=dict(start=start, end=end, **{"from": start_day, "to": stop_day}),
            coverage=coverage(len(timelines)+len(issues), issues))
    elif part == "page":
        sort = body.get("sort")
        key = "tokens" if sort == "tokens" else "total" if sort == "context" else "updatedAt"
        ordered = sorted((row for row, _, _ in matches), key=lambda row: row[key], reverse=True)
        count = max(1, (len(ordered)+11)//12)
        page = body.get("page")
        index = min(max(page, 0), count-1) if type(page) is int else 0
        response["page"] = dict(items=ordered[index*12:index*12+12], index=index, count=count,
            total=len(ordered), scopeTotal=len(scoped), groups=[dict(key=k, count=v) for k,v in group_counts.items()])
    elif part == "days":
        response["today"] = day_key(now)
        response["days"] = []
        for key in sorted(calendar):
            value = calendar[key]
            value["costUsd"] = cost_read(book, *value.pop("costs"))["usd"]
            response["days"].append(value)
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
                    row["last"] = max(row["last"], data["last"].get((field, name), 0))
                    if name not in seen:
                        row["sessions"] += 1
                        seen.add(name)
        response["tally"] = dict(field=field, stats=sorted(stats.values(), key=lambda row: (-row["n"], -row["last"], row["name"])))
    else:
        projects = {}
        for row, _, _ in matches:
            key = group_of(row)
            project = projects.setdefault(key, dict(key=key, tokens=0, sessions=0))
            project["tokens"] += row["tokens"]
            project["sessions"] += 1
        response["projects"] = sorted((v for v in projects.values() if v["tokens"] > 0),
                                      key=lambda row: (-row["tokens"], row["key"]))
    revision = hashlib.sha256(json.dumps(response, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()
    if body.get("revision") == revision:
        return dict(revision=revision, unchanged=True)
    return dict(response, revision=revision)
