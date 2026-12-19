"""Share one incremental fold across live projections and authenticated detail reads."""
import asyncio
from collections import OrderedDict
import logging
import time
from types import SimpleNamespace
import weakref

from dsh.session.session_query import SessionQueryError
from .overview import OverviewRow, activity_view
from .timeline import Timeline


KERNEL_KEYS = ("sessionStats", "tokenUsage", "contextBreakdown")
ACTIVITY_EVENTS = {"assistant/message", "step/end", "tool/call", "tool/result",
                   "user/message", "developer/message", "tool/ptc-dispatch-start", "tool/ptc-dispatch"}
DETAIL_EVENTS = ACTIVITY_EVENTS.union({
    "request/header", "request/context", "system/message", "plan/mode", "compaction/summary",
    "compaction/prune", "job/registered", "job/settled", "goal/change", "team/task", "todo/write",
    "subagent/catalog", "team/member", "turn/end",
})
PROJECTIONS = {"contextTimeline": DETAIL_EVENTS, "contextActivity": ACTIVITY_EVENTS}


def relevant(event, events):
    return event["type"] in events or "surfaceOp" in event


class TimelineStore:
    def __init__(self, ctx, prices, bounds=None):
        self.ctx = ctx
        self.prices = prices
        self.bounds = bounds
        self.details = OrderedDict()
        self.scan_lock = None
        self.rows = {}
        self.listed = None

    def close(self):
        self.details.clear()
        self.rows.clear()
        self.listed = None

    def remember(self, identity, key, value):
        self.details[identity] = key, value
        self.details.move_to_end(identity)
        if len(self.details) > 8:
            self.details.popitem(last=False)
        return value

    def remember_prepared(self, observation, value, persistence):
        # The durable log can end with session/end-seed or title metadata.
        # Its cursor and each wire projection's last relevant event differ.
        value.projection_cuts = {
            name: next((int(event["seq"])+1 for event in reversed(observation.events)
                        if relevant(event, events)), 0)
            for name, events in PROJECTIONS.items()
        }
        key = (persistence, observation.revision, value.header.createdAt, observation.cursor)
        return self.remember(value.header.id, key, value)

    def live(self, session, signal=None):
        identity, cut = session.id, session.seq
        cached = self.details.get(identity)
        if cached and cached[1].live and cached[0]() is session and cached[1].next_seq <= cut:
            value = cached[1]
            self.details.move_to_end(identity)
            if value.next_seq < cut:
                try:
                    events = session.snapshotEvents(value.next_seq, cut)
                    value.extend(events, session.inheritedEventCount, signal)
                    value.stats = {}
                except BaseException:
                    # A cancelled fold may have already applied a prefix of an event.
                    self.details.pop(identity, None)
                    raise
            return value
        view = SimpleNamespace(source="live", header=session.header, projections=None,
                               events=session.snapshotEvents(0, cut), inheritedEventCount=session.inheritedEventCount)
        return self.remember(identity, weakref.ref(session), Timeline(view, signal, self.bounds))

    async def read(self, identity, signal, stats=False, keep=True):
        signal.throwIfAborted()
        query = self.ctx.get("sessionQuery")
        sessions = self.ctx.get("sessions")
        session = sessions.get(identity)
        if session is None:
            # Only a stats request needs the prepared session's kernel projections.
            observation = await query.observeSession(identity, dict(signal=signal, projectionMode="all" if stats else "none"))
            try:
                if observation.source != "live":
                    key = (self.ctx.get("sessionPersistence"), observation.revision,
                           observation.header.createdAt, observation.cursor)
                    cached = self.details.get(identity)
                    if cached and not cached[1].live and cached[0] == key:
                        if stats:
                            cached[1].stats = (observation.projections or {}).get("values", {})
                        self.details.move_to_end(identity)
                        return cached[1]
                    value = await Timeline.prepared(observation, signal, self.bounds)
                    value.revision = observation.revision
                    # Attaching a session while the cold fold yielded must not
                    # replace an already newer live entry.
                    # A cold session opened from the overview still needs its
                    # model on the first Fleet render, before it attaches.
                    # Fill vacant slots only, never evict an open conversation
                    # just because the overview scanned another session.
                    vacant = len(self.details) < 8 and value.next_seq <= 2000
                    if (keep or vacant or identity in self.details) and sessions.get(identity) is None:
                        self.remember_prepared(observation, value, key[0])
                    return value
                session = sessions.get(identity)
                if session is None:
                    return Timeline(observation, signal, self.bounds)
            finally:
                observation.dispose()
        value = self.live(session, signal)
        if stats:
            snapshot = self.ctx.get("sessionProjections").snapshot(session, KERNEL_KEYS)
            value.stats = snapshot["values"]
        return value

    def register(self, registry, key, events):
        # A checkpoint needs only a revision marker. Reuse a prepared fold
        # for the same session cut before the Session controller attaches it.
        def init(header, _cut):
            return dict(id=header.id, createdAt=header.createdAt, rev=0)

        def apply(state, event):
            if not relevant(event, events):
                return state
            return dict(state, rev=int(event["seq"])+1)

        def view(state):
            session = self.ctx.get("sessions").get(state["id"])
            try:
                if session is None:
                    cached = self.details.get(state["id"])
                    if not cached or cached[1].live or cached[0][0] is not self.ctx.get("sessionPersistence"):
                        return None
                    value = cached[1]
                    if value.header.createdAt != state["createdAt"] or value.projection_cuts[key] != state["rev"]:
                        return None
                else:
                    if session.header.createdAt != state["createdAt"] or session.seq < state["rev"]:
                        return None
                    value = self.live(session)
                if key == "contextActivity":
                    return activity_view(value.activity)
                return value.head(self.prices.value)
            except Exception:
                # Never let diagnostics interrupt session append or persistence.
                logging.getLogger(__name__).exception("Context projection %s unavailable", key)
                return None

        registry.register(dict(key=key, stateVersion=1, init=init, apply=apply, stateSchema=lambda value: value,
                               wire=dict(view=view, viewSchema=lambda value: value, summary=False)))

    def register_projections(self, registry):
        for key, events in PROJECTIONS.items():
            self.register(registry, key, events)

    async def overview_row(self, identity, signal, check_disk):
        previous = self.rows.get(identity)
        session = self.ctx.get("sessions").get(identity)
        if session is not None:
            if previous and previous[0] and previous[0]() is session and previous[2].next_seq == session.seq:
                return previous
            return weakref.ref(session), None, OverviewRow(self.live(session, signal))
        if previous and previous[0] is None:
            if not check_disk:
                return previous
            persistence = self.ctx.get("sessionPersistence")
            if persistence is not None:
                try:
                    stat = await persistence.stat(identity, dict(signal=signal))
                    if (stat and (persistence, stat.get("revision")) == previous[1]
                            and self.ctx.get("sessions").get(identity) is None):
                        return previous
                except Exception:
                    # Let sessionQuery perform its normal error classification.
                    signal.throwIfAborted()
        value = await self.read(identity, signal, keep=False)
        if value.live:
            session = self.ctx.get("sessions").get(identity)
            if session is not None:
                return weakref.ref(session), None, OverviewRow(value)
        return None, (self.ctx.get("sessionPersistence"), getattr(value, "revision", None)), OverviewRow(value)

    async def selected(self, identities, signal):
        if not identities:
            rows, _ = await self.corpus(signal)
            return rows
        rows = []
        for identity in sorted(identities):
            signal.throwIfAborted()
            try:
                entry = await self.overview_row(identity, signal, True)
            except SessionQueryError:
                continue
            rows.append(entry[2])
            if identity in self.rows or len(self.rows) < 256:
                self.rows[identity] = entry
        return rows

    async def corpus(self, signal):
        # Python 3.8 binds asyncio.Lock to the current loop at construction.
        if self.scan_lock is None:
            self.scan_lock = asyncio.Lock()
        async with self.scan_lock:
            signal.throwIfAborted()
            now = time.monotonic()
            check_disk = self.listed is None or now - self.listed[0] >= 3
            if check_disk:
                records = await self.ctx.get("sessionQuery").listSessions(signal)
                identities = [record["header"].id for record in records]
            else:
                identities = list(self.listed[1])
                known = set(identities)
                identities.extend(session.id for session in self.ctx.get("sessions").list() if session.id not in known)
            rows, issues = {}, []
            for index, identity in enumerate(identities):
                if index % 8 == 0:
                    await asyncio.sleep(0)
                signal.throwIfAborted()
                try:
                    rows[identity] = await self.overview_row(identity, signal, check_disk)
                except SessionQueryError as error:
                    issues.append(dict(id=identity, reason=error.code))
            if check_disk:
                self.listed = time.monotonic(), identities
            self.rows = rows
            return [row[2] for row in rows.values()], issues
