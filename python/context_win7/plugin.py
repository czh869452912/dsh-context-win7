import asyncio
from collections import Counter
import json
import time

from dsh.core.abort import AbortController
from dsh.plugin_api import Plugin, Remote, TypertRemoteService
from dsh.session.session_query import SessionQueryError
from dsh.typert.principal import field
from dsh.typert.remote import RemoteError

from .insights import summarize


NAME = "dsh-context-win7"


def row_of(record):
    header = record["header"]
    return dict(id=header.id, createdAt=header.createdAt, live=record["live"],
                parent=header.parentSession if header.origin == "subagent" else None)


class ContextService(TypertRemoteService):
    def __init__(self, ctx):
        super().__init__(ctx, "contextWin7")
        self.scan_lock = asyncio.Lock()

    def owner_only(self):
        invocation = self.ctx.invocation
        if invocation is not None and field(field(field(invocation, "peer"), "principal"), "kind") != "owner":
            raise RemoteError("context-win7/forbidden", "Context Insights requires the owner connection.", {})

    async def load(self, session_id, signal, detail=True):
        if not isinstance(session_id, str) or not session_id or len(session_id) > 512:
            raise RemoteError("context-win7/invalid-id", "Invalid session identifier.", {})
        try:
            observation = await self.ctx.get("sessionQuery").observeSession(
                session_id, dict(signal=signal, projectionMode="none"))
        except SessionQueryError as error:
            raise RemoteError("context-win7/session-unavailable", "The session cannot be read.",
                              dict(reason=error.code)) from error
        try:
            signal.throwIfAborted()
            return summarize(observation, detail)
        finally:
            observation.dispose()

    @Remote
    async def snapshot(self, session_id, signal):
        self.owner_only()
        return json.dumps(await self.load(session_id, signal), ensure_ascii=True)

    @Remote
    async def fleet(self, session_id, signal):
        self.owner_only()
        query = self.ctx.get("sessionQuery")
        records = {record["header"].id: row_of(record) for record in await query.listSessions(signal)}
        if session_id not in records:
            raise RemoteError("context-win7/session-unavailable", "The session cannot be read.", {})
        parent = records.get(records[session_id]["parent"])
        children = [item for item in records.values() if item["parent"] == session_id]
        selected = [("self", records[session_id])]
        if parent:
            selected.append(("parent", parent))
        selected.extend(("child", child) for child in children)
        return json.dumps([dict(item, relation=relation) for relation, item in selected], ensure_ascii=True)

    @Remote
    async def overview(self, days, signal):
        self.owner_only()
        if type(days) not in (int, float) or days not in (1, 7, 30):
            raise RemoteError("context-win7/invalid-range", "Select a 1, 7 or 30 day range.", {})
        through = int(time.time() // 86400)
        start = through - int(days) + 1
        query = self.ctx.get("sessionQuery")
        daily, tools, skills = Counter(), Counter(), Counter()
        rows = []
        failures = 0
        async with self.scan_lock:
            for record in await query.listSessions(signal):
                signal.throwIfAborted()
                try:
                    summary = await self.load(record["header"].id, signal, detail=False)
                except RemoteError as error:
                    if error.code != "context-win7/session-unavailable":
                        raise
                    failures += 1
                    continue
                active = int(summary["lastActive"] // 86400000)
                in_range = {day: count for day, count in summary["daily"].items() if start <= day <= through}
                daily.update(in_range)
                if start <= active <= through or in_range:
                    tools.update(summary["toolCounts"])
                    skills.update(summary["skillCounts"])
                    rows.append(dict(row_of(record), title=summary["title"], time=summary["lastActive"],
                                     tokens=sum(in_range.values())))
        rows.sort(key=lambda row: row["time"], reverse=True)
        return json.dumps(dict(sessions=rows, unavailable=failures, total=sum(daily.values()),
                               days=[dict(day=day, tokens=daily[day]) for day in range(start, through + 1)],
                               tools=tools.most_common(12), skills=skills.most_common(12)), ensure_ascii=True)


class ContextPlugin(Plugin):
    id = NAME
    name = NAME
    inject = ["sessionQuery", "commands"]

    def apply(self, ctx, config):
        service = ContextService(ctx)

        async def command(invocation):
            if invocation.raw_input.strip():
                return dict(kind="error", text="Usage: /context")
            result = await service.load(invocation.agent.session.id, invocation.signal or AbortController().signal)
            usage = result["usage"]
            return dict(kind="success", text="Context · {} events · {} turns · {} tool calls\n"
                        "Recorded usage: {:,} tokens\nEstimated composition: {}".format(
                            result["events"], result["turns"], result["tools"], sum(usage.values()),
                            ", ".join("{} {:,}".format(key, value) for key, value in result["composition"].items())))

        ctx.get("commands").register(dict(name="context", definitionId=NAME,
                                          description="Inspect the current session context", handler=command))
