"""Host side of the upstream dsh-context Cordis bundle."""
import asyncio
from collections import OrderedDict
import json
import logging
import os
import time

from dsh.plugin_api import Plugin, Schema
from dsh.session.session_query import SessionQueryError
from .fleet import fleet_detail
from .insights import commands, delta, detail, facts, history
from .overview import coverage, overview
from .timeline import Timeline, header_record


NAME = "dsh-context"
VERSION = "0.87.2"
TIMELINE_ROUTES = dict(commands=commands, delta=delta, detail=detail, facts=facts, history=history)
SETTINGS = {
    "defaultPlacement": ("all", "tab", "sidebar", "hide"),
    "defaultGranularity": ("step", "turn"),
    "defaultTimelineMode": ("total", "delta"),
    "defaultDeltaBase": ("step", "turn"),
    "defaultToolSort": ("count", "size", "name"),
    "defaultFileSort": ("lines", "count", "latest", "path", "name"),
    "insightsEntry": ("show", "hide"),
    "defaultDurationCurve": ("show", "hide"),
    "overviewAutoSteps": ("100", "200", "300", "off"),
    "defaultOverviewRange": ("30d", "today", "7d"),
    "fleetTab": ("show", "hide"),
    "balanceSource": ("account", "api"),
}


def envelope(value=None, code=None, message=None, **extra):
    data = dict(ok=True, value=value, **extra) if code is None else dict(ok=False, error=dict(code=code, message=message))
    return dict(status=200, headers={"content-type": "application/json; charset=UTF-8", "cache-control": "no-store"},
                body=json.dumps(data, ensure_ascii=True, allow_nan=False))


def session_id(value):
    if not isinstance(value, str) or not value or len(value) > 512:
        raise ValueError("missing or invalid sessionId")
    return value


def ids_of(body):
    if not isinstance(body.get("ids"), list):
        raise ValueError("missing ids")
    return list(dict.fromkeys(session_id(value) for value in body["ids"][:128]))


class ContextRoutes:
    def __init__(self, ctx):
        self.ctx = ctx
        self.timeline_cache = OrderedDict()
        self.scan_lock = asyncio.Lock()
        self.overview_rows = None

    async def observe(self, identity, signal, projections="none"):
        return await self.ctx.get("sessionQuery").observeSession(identity, dict(
            signal=signal, projectionMode=projections))

    async def timeline(self, identity, signal):
        observation = await self.observe(identity, signal, "all")
        try:
            key = (observation.source, getattr(observation, "revision", None),
                   observation.header.createdAt, observation.cursor)
            cached = self.timeline_cache.get(identity)
            if cached and cached[0] == key:
                self.timeline_cache.move_to_end(identity)
                return cached[1]
            value = Timeline(observation, signal)
            self.timeline_cache[identity] = key, value
            self.timeline_cache.move_to_end(identity)
            if len(self.timeline_cache) > 8:
                self.timeline_cache.popitem(last=False)
            return value
        finally:
            observation.dispose()

    async def fetch(self, name, request):
        signal = request["signal"]
        try:
            body = json.loads(request["body"] or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body must be an object")
            signal.throwIfAborted()
            if name in TIMELINE_ROUTES:
                value = await self.timeline(session_id(body.get("sessionId")), signal)
                return envelope(TIMELINE_ROUTES[name](value, body))
            handler = getattr(self, "serve_" + name)
            return await handler(body, signal)
        except (ValueError, TypeError, KeyError) as error:
            return envelope(code="dsh-context/bad-request", message=str(error))
        except SessionQueryError:
            return envelope(None)
        except Exception:
            signal.throwIfAborted()
            logging.getLogger(__name__).exception("dsh-context route %s", name)
            return envelope(code="gateway/internal", message="Context data is unavailable")

    async def serve_heads(self, body, signal):
        rows = {}
        for identity in ids_of(body):
            try:
                value = await self.timeline(identity, signal)
            except SessionQueryError:
                continue
            row = dict(head=value.head())
            if value.rev:
                row["asOfSeq"] = value.rev-1
            rows[identity] = row
        return envelope(rows)

    async def serve_snapshot(self, body, signal):
        heads = await self.serve_heads(body, signal)
        values = json.loads(heads["body"])["value"]
        return envelope({key: dict(contextTimeline=row["head"]) for key, row in values.items()})

    async def corpus(self, signal):
        now = time.monotonic()
        async with self.scan_lock:
            if self.overview_rows is not None and now - self.overview_rows[0] < 3:
                return self.overview_rows[1:]
            records = await self.ctx.get("sessionQuery").listSessions(signal)
            rows, issues = [], []
            for index, record in enumerate(records):
                if index % 4 == 0:
                    await asyncio.sleep(0)
                signal.throwIfAborted()
                identity = record["header"].id
                try:
                    rows.append(await self.timeline(identity, signal))
                except SessionQueryError as error:
                    issues.append(dict(id=identity, reason=error.code))
            self.overview_rows = time.monotonic(), rows, issues
            return rows, issues

    async def serve_overview(self, body, signal):
        if body.get("part") not in ("summary", "days", "page", "tally", "projects"):
            raise ValueError("unknown overview part")
        rows, issues = await self.corpus(signal)
        workspace = self.ctx.get("workspaces")
        archived = set(workspace.archivedSessionIds) if workspace is not None else set()
        groups = {identity: item.id for item in workspace.list() for identity in item.sessionIds} if workspace is not None else {}
        selected = [row for row in rows if row.header.origin != "subagent"]
        return envelope(overview(body, selected, archived, groups, int(time.time()*1000), issues))

    async def serve_backfill(self, body, signal):
        rows, issues = await self.corpus(signal)
        return envelope(coverage=coverage(len(rows)+len(issues), issues))

    async def serve_fleet(self, body, signal):
        async def load(identity):
            observation = await self.observe(identity, signal)
            try:
                detail, members = fleet_detail(observation, body.get("mode") == "history")
                return observation.header.createdAt, detail, members
            finally:
                observation.dispose()
        if "ids" in body:
            ids = ids_of(body)
            rows, missing = {}, []
            for identity in ids:
                try:
                    _, rows[identity], _ = await load(identity)
                except SessionQueryError:
                    missing.append(identity)
            return envelope(dict(rows=rows, missing=missing, total=len(ids)))
        identity = session_id(body.get("sessionId"))
        created, detail, members = await load(identity)
        if body.get("summary") is True:
            count = dict(readAt=int(time.time()*1000), messagesTotal=detail["messagesTotal"],
                         delegationsCount=len(detail["delegations"]))
            return envelope(dict(rootId=identity, rootCreatedAt=created, detail=detail, members=members,
                                 familySize=len(members)+1, counts={identity: count}))
        return envelope(detail)

    async def serve_version(self, body, signal):
        return envelope(dict(ready=True, failed=False, checkedAt=int(time.time()*1000),
                             current=VERSION, updateAvailable=None))

    async def serve_balance(self, body, signal):
        return envelope(dict(api=None, account=None))

    async def serve_skills(self, body, signal):
        identity = body.get("sessionId")
        registry = self.ctx.get("skills")
        options = dict(signal=signal)
        agent = self.ctx.get("agents").get(identity) if isinstance(identity, str) else None
        if agent is not None:
            registry = agent.ctx.get("skills")
            if agent.session.header.cwd:
                options["cwd"] = agent.session.header.cwd
        elif isinstance(body.get("cwd"), str):
            options["cwd"] = body["cwd"]
        if registry is None:
            return envelope(None)
        rows = await registry.list(options)
        return envelope(dict(skills=[{key: row[key] for key in ("name","description","path","source")
                                      if isinstance(row.get(key), str)} for row in rows[:512]]))

    async def serve_recom(self, body, signal):
        return envelope([], degraded=True)

    async def serve_attachment(self, body, signal):
        identity = session_id(body.get("sessionId"))
        wanted = session_id(body.get("attachmentId"))
        store = self.ctx.get("attachments")
        if store is None:
            return envelope(None)
        observation = await self.observe(identity, signal)
        try:
            for event in reversed(observation.events):
                data = event["data"]
                pending = list(data.get("message", data).get("content", [])) if isinstance(data.get("message", data), dict) else []
                while pending:
                    block = pending.pop()
                    if not isinstance(block, dict):
                        continue
                    kind = block.get("type")
                    if kind == "tool-result":
                        pending.extend(block.get("content", []))
                    ref = block.get("attachment")
                    if kind not in ("file", "image") or not isinstance(ref, dict) or ref.get("attachmentId") != wanted:
                        continue
                    path = store.fileHostPath(ref) if kind == "file" else store.imageHostPath(ref)
                    return envelope(dict(path=path) if isinstance(path, str) and os.path.isfile(path) else None)
        finally:
            observation.dispose()
        return envelope(None)


def fold_headers(state, event):
    if event["type"] != "request/header":
        return state
    return dict(headers=(state["headers"] + [header_record(event)])[-128:])


class ContextPlugin(Plugin):
    id = NAME
    name = NAME
    inject = ["connection", "sessionQuery", "sessionProjections"]
    Config = Schema.object({
        **{key: Schema.union([Schema.const_(choice) for choice in choices]).default(choices[0]).volatile()
           for key, choices in SETTINGS.items()},
        "promptPrefix": Schema.string().default("").volatile(),
        "promptSuffix": Schema.string().default("").volatile(),
    })

    def apply(self, ctx, config):
        projections = ctx.get("sessionProjections")
        projections.register(dict(key="contextHeaders", stateVersion=1, init=lambda *_: dict(headers=[]),
                                  apply=fold_headers, stateSchema=lambda value: value,
                                  wire=dict(view=lambda state: state, viewSchema=lambda value: value)))
        service = ContextRoutes(ctx)
        ctx.set_service("contextWin7", service)
        names = tuple(TIMELINE_ROUTES) + ("heads", "snapshot", "overview", "backfill", "fleet",
                                         "version", "balance", "skills", "recom", "attachment")
        connection = ctx.get("connection")
        for name in names:
            async def fetch(request, route=name):
                return await service.fetch(route, request)
            connection.fetch.register(dict(path="/api/dsh-context/" + name, methods=["POST"],
                                           requestBody="buffered", fetch=fetch))

        def prompt(child):
            system = child.get("systemPrompt")
            get_order = system.getSectionOrder
            for key, anchor, offset in (("promptPrefix", "HARNESS_IDENTITY", -1000),
                                         ("promptSuffix", "DEPLOYMENT_PERSONA_SUFFIX", 1000)):
                def text(_, field=key):
                    value = config[field]
                    get = getattr(value, "get", None)
                    return get() if callable(get) else value
                system.section(dict(name="dsh-context:" + key, order=get_order(anchor)+offset,
                                    interpolate=False, text=text))
        ctx.inject(["systemPrompt"], prompt)
