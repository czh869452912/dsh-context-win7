"""0.97 wire and performance regressions. Run with the rc.3 Host and python/ on PYTHONPATH."""
import asyncio
from collections import Counter
from datetime import datetime
import json
from types import SimpleNamespace

import pytest

from context_win7.attachments import adapt_session_images
from context_win7.insights import commands, delta, detail, facts, history
from context_win7.metering import Step, billed_parts, stream_timing
from context_win7.operations import command_record
from context_win7.overview import OverviewRow, activity_view, overview, series_of
from context_win7.session_compat import install_cache_reader, warm_metadata
from context_win7.store import KERNEL_KEYS, TimelineStore
from context_win7.timeline import DEFAULT_BOUNDS, Timeline, day_key
from dsh.core.abort import AbortController, AbortError
from dsh.typert.remote import RemoteError


NOW = int(datetime(2026, 11, 17, 12).timestamp() * 1000)


def event(seq, kind, delta_ms=None, **data):
    return dict(type=kind, seq=seq, time=NOW + (seq*10 if delta_ms is None else delta_ms), data=data)


def user(seq, text="question"):
    return dict(event(seq, "user/message", role="user", source=dict(kind="user"),
                      content=[dict(type="text", text=text)]), surfaceOp="append")


def assistant(seq, turn=1, step=1):
    return dict(event(seq, "assistant/message", turn=turn, step=step, stream=[],
                      usage=dict(inputTokens=10, cacheReadTokens=3, outputTokens=2, totalTokens=15),
                      message=dict(role="assistant", source=dict(kind="model", provider="example", model="demo"),
                                   content=[dict(type="text", text="response %d" % seq)])), surfaceOp="append")


def observation(events, source="live", identity="session", revision="r1"):
    header = SimpleNamespace(id=identity, createdAt=NOW, version=4, origin="user", cwd="C:/demo")
    return SimpleNamespace(events=events, cursor=len(events)-1, inheritedEventCount=0, header=header,
                           source=source, projections=None, revision=revision, dispose=lambda: None)


def fold(events, identity="session"):
    return Timeline(observation(events, identity=identity), AbortController().signal)


def test_brief_preserves_opener_and_response_across_compaction():
    events = [user(0, "hello " * 25)]
    for seq in range(1, 6):
        item = user(seq, "note %d" % seq)
        item["data"]["source"] = dict(kind="notification")
        events.append(item)
    events.extend([assistant(6), assistant(7, step=2), event(8, "plan/mode", active=True),
                   dict(user(9, "summary"), surfaceOp=dict(op="replace", startSeq=0, endSeq=7)),
                   assistant(10, turn=2)])
    model = fold(events)
    result = facts(model, dict(parts=["recent", "brief", "series", "unrecognized"]))
    parts = result["parts"]
    assert set(parts) == {"recent", "brief", "series"}
    assert len(parts["brief"][0]["opener"]["text"]) == 80
    assert [node["seq"] for node in parts["brief"][0]["inputs"]] == [1, 2, 3]
    assert parts["brief"][0]["hiddenInputs"] == 2
    assert "opener" not in parts["brief"][1]
    assert parts["brief"][1]["response"]["text"] == "response 7"
    assert parts["brief"][2]["opener"]["text"] == "summary"
    assert all(ev["seq"] > 6 for ev in parts["recent"]["events"])
    tail = facts(model, dict(parts=["brief", "recent"], window=dict(requestsTail=2)))["parts"]
    assert tail["brief"] == parts["brief"][1:]
    assert [row["seq"] for row in tail["recent"]["requests"]] == [7, 10]
    assert detail(model, dict(head=True)) == dict(rev=11, head=model.head())


def test_facts_reads_only_requested_parts_and_enforces_independent_caps():
    model = fold([])
    model.requests = [dict(seq=i, total=0) for i in range(1700)]
    model.files = [dict(seq=i) for i in range(403)]
    model.commands = [dict(seq=i) for i in range(405)]
    model.spans = [dict(start=i, end=i+1) for i in range(2010)]
    def unexpected(*_):
        pytest.fail("unexpected full head/surface collection")
    model.head = model.surface = unexpected
    data = facts(model, dict(parts=["requests", "files", "commands", "spans"],
                             window=dict(requestsTail=10000, filesTail=3, commandsTail=0)))["parts"]
    assert len(data["requests"]) == 1500
    assert len(data["spans"]) == 2000
    assert data["files"]["fileOpsFloor"] == 399
    assert data["commands"]["commandsFloor"] == 403
    assert data["commands"]["commands"] == [dict(seq=404)]
    assert len(commands(model, {})["commands"]) == 400


def test_history_milestone_filter_and_boundary_anchors():
    model = fold([user(0), assistant(1), event(2, "plan/mode", active=True), assistant(3, turn=2)])
    model.events = [dict(seq=0, kind="inject", name="ordinary"), dict(seq=1, kind="model"),
                    dict(seq=2, kind="mode"), dict(seq=2, kind="inject", sub="skill"),
                    dict(seq=2, kind="todo-add"), dict(seq=4, kind="inject", name="team-message")]
    last = history(model, dict(part="milestones", limit=1))
    assert last["total"] == 4 and last["beforeSeq"] == 4 and last["rows"][0]["ord"] == 5
    page = history(model, dict(part="milestones", beforeSeq=4, limit=1))
    assert [row["ord"] for row in page["rows"]] == [3, 4]
    assert page["rows"][0]["fromTurn"] == 1 and page["rows"][0]["turn"] == 2
    assert model.events[3] == dict(seq=2, kind="inject", sub="skill")
    assert history(model, dict(part="nodes", beforeIndex=0))["rows"] == []
    with pytest.raises(ValueError):
        history(model, dict(part="invalid"))


def test_system_and_tool_delta_excludes_replaced_nodes_at_the_exact_cut():
    def system(seq, text, op="append"):
        message = dict(role="system", content=[dict(type="text", text=text)],
                       source=dict(reset=op != "append", complete=True,
                                   sections=[dict(name="persona", state="active", order=2, contentIndex=0)]))
        return dict(event(seq, "system/message", message=message), surfaceOp=op)
    model = fold([system(0, "one"), system(1, "two"), user(2),
                  system(3, "new", dict(op="replace", startSeq=0, endSeq=0))])
    model.headers = [dict(seq=0, tools=[dict(name="same", tokens=10), dict(name="removed", tokens=12)]),
                     dict(seq=3, tools=[dict(name="same", tokens=15), dict(name="added", tokens=11)])]
    assert [node["seq"] for node in delta(model, dict(seq=2))["viewSystems"]] == [0, 1]
    # The pre-request cut excludes the replacement itself and what it shadowed.
    assert [node["seq"] for node in delta(model, dict(seq=3))["viewSystems"]] == [1]
    change = delta(model, dict(baseSeq=2))
    assert change["viewNodes"] == [] and change["added"][0]["seq"] == 2
    assert [node["seq"] for node in change["viewSystems"]] == [3, 1]
    assert change["viewSystem"]["seq"] == 1
    assert change["viewSystem"]["tokens"] == model.current()["system"]
    assert change["systems"][0]["rebuilt"] and change["systems"][0]["position"] == 0
    assert change["removedSystems"] == facts(model, dict(parts=["systemArchive"]))["parts"]["systemArchive"]
    assert change["counts"]["tools"] == change["removedCounts"]["tools"] == 1
    assert change["tokenUp"]["tools"] == 16 and change["tokens"]["tools"] == 11
    assert change["tokenDown"]["tools"] == 12
    assert change["header"]["tools"] == [dict(name="added", tokens=11)]


def test_restored_numeric_image_dimensions_and_command_ordinals():
    first = user(0)
    first["data"]["content"].append(dict(type="image", attachment=dict(width=1, height=1, bytes=69)))
    cold = json.loads(json.dumps(first), parse_int=float)
    before = fold([first, assistant(1)])
    after = fold([cold, assistant(1)])
    assert before.current() == after.current() and before.requests == after.requests
    assert before.current()["user"] > 180
    row = command_record("pwsh", dict(command="x"*4100), event(4, "tool/call", step=1.0, turn=2.0))
    assert row["step"] == 1 and row["turn"] == 2 and row["cmdTruncated"] and len(row["cmd"]) == 4096


def test_timing_on_durable_chunks_approvals_and_attempts():
    first, _ = stream_timing([dict(type="text-chunks", time0=5, dt=[3], texts=["", "ok"])], 12)
    assert first == 8
    step = Step(NOW)
    step.observe(event(0, "assistant/attempt", 12, stream=[dict(type="text-chunks", time0=NOW+10, texts=["x"])]))
    row = dict(time=NOW+110, output=8)
    timing = step.decode([dict(type="chunk", time=NOW+20, chunk=dict(type="block-start", blockType="text"))], row)
    assert timing["ttftMs"] == 10 and row["tps"] == 80
    step.observe(event(1, "approval/asked", 120, id="a"))
    step.observe(event(2, "approval/asked", 130, id="b"))
    step.observe(event(3, "approval/decided", 200, id="a"))
    step.observe(event(4, "approval/decided", 230, id="b"))
    figures, spans, active = step.finish(NOW+300)
    assert figures["wallMs"] == 300 and figures["idleMs"] == 110 and active == 190
    assert sum(row["end"] - row["start"] for row in spans) == active
    assert all(a["end"] <= b["start"] for a, b in zip(spans, spans[1:]))


def test_session_image_compatibility_preserves_authorization_and_disposes():
    ref = dict(attachmentId="owned", width=1, height=2, bytes=10, mediaType="image/png")
    request = dict(sessionId="session", attachment=ref)
    calls, cleanup = [], []

    class Commands:
        async def attachment(self, body):
            calls.append(body)
            if body["sessionId"] != "session":
                raise PermissionError()
            if body["attachmentId"] != "owned":
                raise RemoteError("session/attachment-invalid", "Not referenced", {})
            return dict(attachment=ref, data="data")

    async def check():
        current = Commands()
        controller = SimpleNamespace(commands=current)
        ctx = SimpleNamespace(get=lambda name: controller, disposable=cleanup.append)
        adapt_session_images(ctx)
        assert (await current.attachment(request))["attachment"] == ref
        assert calls == [request, dict(request, attachmentId="owned")] and "attachmentId" not in request
        with pytest.raises(PermissionError):
            await current.attachment(dict(request, sessionId="other"))
        assert len(calls) == 3
        for change in (dict(attachmentId="other"), dict(mediaType="image/gif"), dict(width=True), dict(bytes=1)):
            with pytest.raises(RemoteError):
                await current.attachment(dict(request, attachment=dict(ref, **change)))
        cleanup.pop()()
        assert "attachment" not in vars(current)
        with pytest.raises(KeyError):
            await current.attachment(request)

        async def native(body):
            assert body is request
            return "native"
        current.attachment = native
        adapt_session_images(ctx)
        assert await current.attachment(request) == "native"
        cleanup.pop()()
        assert current.attachment is native
        adapt_session_images(ctx)
        current.attachment = other = Commands().attachment
        cleanup.pop()()
        assert current.attachment is other

    asyncio.run(check())


def test_overview_ignores_auto_created_sessions_and_orders_by_last_user_prompt():
    empty = fold([event(0, "permission/preset", preset="workspace-write"),
                  event(1, "sandbox/mode", mode="workspace-write")], "auto")
    opened = OverviewRow(empty)
    empty.extend([event(2, "turn/start", turn=1)], 0, None)
    row = fold([event(0, "turn/start", turn=1), user(1), assistant(2),
                event(3, "turn/end", turn=1), event(4, "session/title", title="renamed")])
    for part in ("page", "summary", "projects"):
        result = overview(dict(part=part), [opened, OverviewRow(row)], set(), {}, NOW, [])
        if part == "page":
            only, = result["page"]["items"]
            assert only["title"] == "renamed" and only["updatedAt"] == NOW+10
        elif part == "summary":
            assert result["summary"]["sessionsTotal"] == 1
        else:
            assert sum(item["sessions"] for item in result["projects"]) == 1
    visible = overview(dict(part="page"), [OverviewRow(empty)], set(), {}, NOW, [])
    assert visible["page"]["items"][0]["title"] == "demo"


def test_overview_rolls_up_children_separately_from_live_heads():
    root = fold([event(0, "turn/start", turn=1), user(1), assistant(2)])
    child = fold([event(0, "turn/start", turn=1), user(1), assistant(2)], "worker")
    child.header.origin, child.header.parentSession = "subagent", root.header.id
    before = OverviewRow(root)
    root.extend([user(3), assistant(4, turn=2)], 0, None)
    assert before.snapshot(None)["contextTimeline"]["counts"]["turns"] == 1
    assert not hasattr(before, "nodes") and not hasattr(before, "requests")
    assert activity_view(before.activity)["days"][day_key(NOW)]["tokens"] == 15
    def response(part, **scope):
        return overview(dict(part=part, scope=scope), [before], set(), {"session": "demo"}, NOW, [],
                        descendants=[OverviewRow(child)])
    summary = response("summary", range="7d")["summary"]
    assert summary["tokens"] == 30 and summary["cacheHit"] == "23.07"
    assert sum(part["value"] for part in summary["tokenParts"]) == 30
    assert len(summary["series"]) == 7
    assert summary["series"][-1]["tokens"] == 30 and all(
        row["tokens"] == 0 for row in summary["series"][:-1])
    assert response("page", group="demo")["page"]["items"][0]["tokens"] == 30
    assert response("page", query="absent")["page"]["items"] == []
    assert response("days")["today"] == day_key(NOW)
    series = series_of("2026-01-01", "2026-11-17", {}, None)
    assert len(series) <= 8 and series[-1]["to"] == "2026-11-17"


def test_token_parts_balance_over_sparse_and_rounded_inputs():
    current = fold([user(0), assistant(1)]).current()
    for input_tokens in (0, 1, 2, 3, 11, 31, 1000):
        for output in (0, 1, 21):
            usage = Counter(input=input_tokens, cacheRead=1, output=output)
            parts = billed_parts(current, usage, Counter(reasoning=1, calls=3, answers=2))
            assert sum(parts.values()) == sum(usage.values()) and all(value >= 0 for value in parts.values())


class LiveSession:
    def __init__(self):
        self.id, self.inheritedEventCount = "session", 0
        self.header = observation([]).header
        self.events, self.ranges = [], []

    @property
    def seq(self):
        return len(self.events)

    def snapshotEvents(self, start, end):
        self.ranges.append((start, end))
        return self.events[start:end]


class Host:
    def __init__(self):
        self.session, self.snapshots = LiveSession(), []
        self.modes, self.revision = [], "r1"

    def get(self, key):
        if key == "session":
            return self.session
        assert key in ("sessions", "sessionProjections", "sessionQuery", "sessionPersistence"), key
        return self

    def list(self):
        return [self.session] if self.session else []

    def snapshot(self, session, keys):
        self.snapshots.append(keys)
        return dict(asOfSeq=session.seq-1, values=dict(sessionStats=dict(count=session.seq)))

    async def observeSession(self, identity, options):
        self.modes.append(options["projectionMode"])
        return observation([user(0, self.revision)], "prepared", identity, self.revision)

    async def stat(self, identity, options):
        return dict(revision=self.revision)

    async def listSessions(self, _):
        return [dict(header=observation([]).header)]


def test_r3_cache_readers_restore_and_never_guess_a_seeded_cut():
    class Cache:
        def cachedSnapshot(self, header, inherited_event_count, keys=None):
            return inherited_event_count, keys

        def cachedPredecessorTitle(self, header, inherited_event_count):
            return inherited_event_count

    cache, cleanup = Cache(), []
    ctx = SimpleNamespace(get=lambda name: cache, disposable=cleanup.append)
    install_cache_reader(ctx)
    header = SimpleNamespace(isSeeded=False)
    keys = {"title", "sessionListMetadata"}
    assert cache.cachedSnapshot(header, keys) == (0, keys)
    assert cache.cachedSnapshot(dict(isSeeded=False)) == (0, None)
    assert cache.cachedPredecessorTitle(header) == 0
    header.isSeeded = True
    assert cache.cachedSnapshot(header, keys) is None
    assert cache.cachedSnapshot(header, 7, keys) == (7, keys)
    assert cache.cachedPredecessorTitle(header) is None
    assert cache.cachedPredecessorTitle(header, 4) == 4
    cleanup.pop()()
    assert vars(cache) == {}
    cache.cachedSnapshot = lambda header, keys=None: "native"
    install_cache_reader(ctx)
    assert not cleanup and cache.cachedSnapshot(header, keys) == "native"


def test_cold_cache_and_fleet_model_use_the_same_session_cut():
    async def run():
        host = Host()
        host.session = None
        registry = {}
        calls, leases = [], []
        events = [event(0, "turn/start", turn=1), user(1),
                  event(2, "request/context", provider="example", model="demo"), assistant(3),
                  event(4, "turn/end", turn=1), event(5, "session/end-seed")]

        async def observe(sid, options):
            assert options["projectionMode"] == "none"
            result = observation(events, "prepared", sid)
            result.dispose = lambda: leases.append(sid)
            return result

        async def stat(sid, options):
            return dict(header=dict(id=sid, isSeeded=sid=="fork"), formatStatus="current",
                        sizeBytes=400000 if sid=="large" else 256, revision="r2" if sid=="stale" else "r1")

        cache = SimpleNamespace(cachedSnapshot=lambda h, keys: {} if h["id"]=="indexed" else None,
                                coldSnapshot=lambda h, cut, source: calls.append(h.id))
        workspace = SimpleNamespace(list=lambda: [SimpleNamespace(sessionIds=[
            "large", "indexed", "fork", "stale", "session", "a", "b", "c", "too-many"])])
        host.observeSession, host.stat = observe, stat
        services = dict(workspaceRegistry=workspace, sessionProjectionCache=cache,
                        sessions=SimpleNamespace(get=lambda sid: None), sessionQuery=host, sessionPersistence=host)
        ctx = SimpleNamespace(get=services.get)
        store = TimelineStore(ctx, SimpleNamespace(value=None))
        signal = AbortController().signal
        await warm_metadata(ctx, store, signal)
        assert calls == ["session", "a", "b", "c"]
        assert leases == ["stale"] + calls
        store.register_projections(SimpleNamespace(register=lambda row: registry.update({row["key"]:row})))
        projection = registry["contextTimeline"]
        state = projection["init"](observation([]).header, 0)
        for record in events:
            state = projection["apply"](state, record)
        assert state["rev"] == 5 and store.details["session"][1].next_seq == 6
        assert store.details["session"][1].projection_cuts["contextActivity"] == 4
        assert projection["wire"]["view"](state)["model"] == "demo"
        assert projection["wire"]["view"](dict(state, rev=1)) is None
        assert projection["wire"]["view"](dict(state, createdAt=0)) is None
        store.close()
        assert projection["wire"]["view"](state) is None
        await store.overview_row("session", signal, True)
        assert projection["wire"]["view"](state)["model"] == "demo"
        for index in range(16):
            await store.overview_row("extra-%d" % index, signal, True)
        assert len(store.details) == 8 and "session" in store.details
        services["sessionPersistence"] = object()
        assert projection["wire"]["view"](state) is None
    asyncio.run(run())


def test_incremental_session_cache_141_turns_and_session_replacement():
    async def run():
        host, signal = Host(), AbortController().signal
        store = TimelineStore(host, SimpleNamespace(value=None))
        original = host.session
        for turn in range(1, 142):
            seq = original.seq
            original.events.extend([user(seq), assistant(seq+1, turn)])
            model = await store.read("session", signal)
            assert model.step_count == turn
        for _ in range(10):
            assert await store.read("session", signal) is model
        assert not host.modes and not host.snapshots
        assert original.ranges == [(n, n+2) for n in range(0, 282, 2)]
        assert (await store.read("session", signal, stats=True)).stats["sessionStats"]["count"] == 282
        assert host.snapshots == [KERNEL_KEYS]
        assert model.current() == fold(original.events).current()
        host.session = LiveSession()
        host.session.events = [user(0, "replacement")]
        assert (await store.read("session", signal)).last_user == "replacement"
        host.session = None
        assert (await store.read("session", signal)).last_user == "r1"
        rows, issues = await store.corpus(signal)
        assert not issues and rows[0].last_user == "r1"
        host.revision = "r2"
        store.listed = None
        assert (await store.corpus(signal))[0][0].last_user == "r2"
        assert host.modes == ["none", "none", "none"]
        store.close()
        assert not store.details and not store.rows
    asyncio.run(run())


def test_cancelled_extension_cannot_poison_cached_timeline():
    original = LiveSession()
    original.events.append(user(0))
    store = TimelineStore(Host(), SimpleNamespace(value=None))
    store.live(original)
    original.events.extend(user(i) for i in range(1, 135))
    class Cancel:
        calls = 0
        def throwIfAborted(self):
            self.calls += 1
            if self.calls == 2:
                raise asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        store.live(original, Cancel())
    assert not store.details
    assert len(store.live(original).nodes) == original.seq


def test_profile_bounds_trim_detail_without_losing_history():
    items = [user(0), assistant(1), assistant(2, step=2), user(3), assistant(4, turn=2),
             assistant(5, turn=2, step=2), user(6), assistant(7, turn=3)]
    bounds = dict(DEFAULT_BOUNDS, maxKeptTurns=2, maxNodes=2, maxRequestSteps=4)
    model = Timeline(observation(items), None, bounds)
    data = facts(model, dict(parts=["series", "brief", "nodes"], window=dict(requestsTail=99)))["parts"]
    assert [row["seq"] for row in data["series"]] == [4, 5, 7]
    assert [row["seq"] for row in data["brief"]] == [4, 5, 7]
    assert data["nodes"]["droppedNodes"] == 6 and data["nodes"]["surfaceFloor"] == 5
    assert history(model, dict(part="requests"))["total"] == 5
    assert history(model, dict(part="nodes"))["total"] == 8
    assert model.head()["counts"]["turns"] == 3


def test_selected_snapshot_skips_unrelated_sessions_and_cold_fold_yields():
    async def run():
        host, signal = Host(), AbortController().signal
        store = TimelineStore(host, SimpleNamespace(value=None))
        host.session.events = [user(0), assistant(1)]
        rows = await store.selected({"session"}, signal)
        assert len(rows) == 1 and store.listed is None and not host.modes
        assert (await store.selected({"session"}, signal))[0] is rows[0]
        controller = AbortController()
        observation_ = observation([event(i, "ignored") for i in range(1001)], "prepared")
        asyncio.get_running_loop().call_soon(controller.abort)
        with pytest.raises(AbortError):
            await Timeline.prepared(observation_, controller.signal, DEFAULT_BOUNDS)
        assert controller.signal.aborted
    asyncio.run(run())


def test_detail_revision_does_not_follow_non_detail_events():
    model = fold([event(0, "turn/start", turn=1), user(1, "a    question\n" + "word " * 80),
                  event(2, "step/start"), event(3, "request/context", model="demo"),
                  assistant(4), event(5, "step/end"), event(6, "turn/end")])
    expected = detail(model, {})
    assert model.next_seq == 7 and expected["rev"] == expected["head"]["detailRev"] == 3
    assert "systemArchive" not in expected and "systems" not in expected["head"]
    assert expected["nodes"][0]["text"] == ("a question " + "word " * 80)[:80]
    assert {"calls", "callTokens", "reasoning"}.isdisjoint(expected["nodes"][1])
    model.extend([event(7, "session/title", title="new title")], 0, None)
    data = facts(model, dict(parts=["head"]))
    assert data["asOfSeq"] == 7 and data["rev"] == 3
    assert detail(model, {}) == expected
    assert history(model, dict(part="requests"))["rev"] == 3
    model.extend([event(8, "todo/write", todos=[dict(content="task", status="pending")]),
                  event(9, "todo/write", todos=[dict(content="task", status="completed"),
                                               dict(content="next", status="pending")])], 0, None)
    assert [r["kind"] for r in model.events] == ["todo-add", "todo-add", "todo-done"]
    assert detail(model, {})["rev"] == 5


def test_command_summary_does_not_scan_history_or_count_a_pending_tool():
    call = event(0, "tool/call", name="pwsh", callId="a", arguments=dict(command="Get-Date"))
    model = fold([call])
    assert {"commandStats", "timingDays", "tokenDays", "toolTally"}.isdisjoint(model.head())
    ack = dict(role="tool", source=dict(callId="a"), content=[dict(type="text", text="started background job one")])
    model.extend([event(1, "job/registered", toolCall=dict(callId="a"), startedAt=NOW+10),
                  dict(event(2, "tool/result", message=ack), surfaceOp="append"),
                  event(3, "job/settled", toolCall=dict(callId="a"), finishedAt=NOW+30,
                        status="completed", detail="exit code: 5")], 0, None)

    class Commands(list):
        def __iter__(self):
            pytest.fail("reading the head should not scan command history")

    model.commands = Commands(model.commands)
    head = model.head()
    assert head["toolTally"] == {"pwsh": 1} and head["detailRev"] == 4
    assert head["commandStats"] == dict(runs=1, failed=1, bg=1, ms=20)
    assert "tokenDays" not in head and "timingDays" in head
