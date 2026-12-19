"""Compare the migrated wire features against fixed fixtures."""
import asyncio
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import time
from threading import Thread

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "python"))
sys.path.insert(0, str(Path(sys.argv[1]).resolve()))

from context_win7.attachments import ImagePreviews, referenced_attachment
from context_win7.catalogue import Balance, Catalogue, account_balance, api_balance, recommendations, store_cache
from context_win7.fleet import fleet_detail
from context_win7.insights import delta, facts
from context_win7.operations import command_record, file_operations, job_event, settle_result
from context_win7.overview import overview, time_window
from context_win7.pricing import add_usage, cost_read, lookup, price_book
from context_win7.timeline import Timeline
from dsh.core.abort import AbortController


def event(seq, stamp, kind, **data):
    return dict(seq=seq, time=stamp, type=kind, data=data)


async def check_network(workspace, fixture):
    seen = []
    catalogue_agents = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            if self.path == "/prices":
                catalogue_agents.append(self.headers.get("User-Agent"))
            payload = fixture["prices"] if self.path == "/prices" else {
                "is_available": True, "balance_infos": [{"currency":"USD", "granted_balance":"1", "topped_up_balance":"4"}]}
            content = json.dumps(payload).encode("ascii")
            self.send_response(200)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            base = "http://127.0.0.1:{}".format(server.server_port)
            async def account(_):
                return dict(status="ready", value=[dict(currency="CNY", balance="3")])
            services = dict(
                deepseekAccount=SimpleNamespace(getBalance=account),
                settings=SimpleNamespace(describe=lambda _: [dict(
                    ns="llm-deepseek", value=dict(apiKeyEnv="TEST_KEY", baseURL=base+"/v1"))]),
                credentials=SimpleNamespace(resolve=lambda ref: dict(value="fixture-only") if ref == "TEST_KEY" else None))
            balance = Balance(SimpleNamespace(get=services.get))
            a, b = await asyncio.gather(balance.read(), balance.read())
            assert a == b and a["api"]["balances"][0]["total"] == 5
            assert a["account"]["balances"][0]["currency"] == "CNY"
            assert seen == [("/user/balance", "Bearer fixture-only")]
            path = workspace / "fetched-prices.json"
            catalog = Catalogue(price_book, base + "/prices", path=path)
            catalog.ensure()
            await catalog.task
            assert catalog.value and Catalogue(price_book, base + "/prices", path=path).value
            assert seen[-1] == ("/prices", None)
            assert catalogue_agents == ["dsh-context-win7"]
        finally:
            server.shutdown()
            thread.join()


def check_latest_contract():
    def system(seq, text, operation):
        return dict(event(seq, 100 + seq, "system/message",
                          message=dict(role="system", content=[dict(type="text", text=text)])), surfaceOp=operation)

    samples = [
        system(0, "Original prompt", "append"),
        system(1, "Additional instruction", "append"),
        system(2, "Replacement prompt", dict(op="replace", startSeq=0, endSeq=0)),
        event(3, 1000, "step/start", turn=1, step=1),
        event(4, 2500, "assistant/message", turn=1, step=1,
              usage=dict(inputTokens=10, outputTokens=40, totalTokens=50),
              stream=[dict(type="chunk", time=1500, chunk=dict(type="text-delta", index=0, text="answer"))]),
        event(5, 2600, "compaction/summary", shadowedTokenCount=5),
    ]
    observed = SimpleNamespace(events=samples, inheritedEventCount=0, cursor=5, source="live",
        header=SimpleNamespace(id="session", createdAt=100, version=4), projections={})
    timeline = Timeline(observed, AbortController().signal)
    # 0.97 keeps the replacement at the original position on the surface.
    assert [row["seq"] for row in timeline.systems] == [2, 1]
    assert timeline.current()["system"] == sum(row["tokens"] for row in timeline.systems)
    previous = delta(timeline, {"seq": 1})
    assert [(row["seq"], row["tokens"]) for row in previous["viewSystems"]] == [(0, 8)]
    assert "text" not in previous["viewSystems"][0]  # System text is lazy in 0.97.
    assert previous["viewSystem"]["tokens"] == previous["viewSystems"][0]["tokens"]
    assert timeline.requests[0]["tps"] == 40
    assert timeline.timing["speedMs"] == 1000 and timeline.timing["speedTokens"] == 40

    def unexpected(*args):
        raise AssertionError("an unrequested part was evaluated")

    timeline.head = timeline.surface = timeline.command_stats = unexpected
    result = facts(timeline, {"parts": ["recent"], "window": {"requestsTail": 1}}, unexpected)
    assert list(result["parts"]) == ["recent"]
    assert result["parts"]["recent"] == dict(requests=timeline.requests, events=timeline.events)

    def timestamp(day, hour=0):
        return int(datetime(2026, 12, day, hour).timestamp() * 1000)

    now = timestamp(10, 23)
    assert time_window({"range": "7d"}, now) == (timestamp(4), None)
    first = overview({"part": "days"}, [], set(), {}, now, [])
    assert first["today"] == "2026-12-10"
    query = {"part": "days", "revision": first["revision"]}
    assert overview(query, [], set(), {}, now, [])["unchanged"]
    assert overview(query, [], set(), {}, timestamp(11), [])["today"] == "2026-12-11"


def cases(workspace, fixture):
    check_latest_contract()
    book = price_book(fixture["prices"])
    wanted_prices = [lookup(book, *pair) for pair in fixture["pairs"]]
    assert wanted_prices[0]["via"] == "provider-alias"
    assert wanted_prices[1] == {"reason": "model-unknown"}
    assert wanted_prices[2] == {"reason": "ambiguous", "candidates": 2}
    usage = {"input": 1000000, "cacheRead": 0, "cacheWrite": 0, "output": 0}
    ledger = {}
    add_usage(ledger, "deepseek-official", "deepseek-v4", 1795654800000, usage)
    assert cost_read(book, ledger)["usd"] == 2
    cache = workspace / "prices.json"
    store_cache(cache, fixture["prices"], time.time())
    assert Catalogue(price_book, "https://example.invalid", path=cache).value == book
    assert api_balance({"is_available": True, "balance_infos":[
        {"currency":"USD", "granted_balance":"1.25", "topped_up_balance":"3"}]})["balances"][0]["total"] == 4.25
    assert account_balance({"status":"ready", "value":[{"currency":"USD", "balance":"3"}],
        "bonusWallets":[{"currency":"USD", "balance":"2"}]})["balances"][0]["granted"] == 2
    assert account_balance({"status":"ready", "value":[{"currency":"USD", "balance":"-1"}]}) is None
    assert recommendations([{"url": "file:///tmp/file"}]) == []
    cmd_event = event(1, 100, "tool/call", turn=1, step=1)
    row = command_record("pwsh", {"command":"Get-Date", "workdir":"C:/work"}, cmd_event)
    job_event(row, "job/registered", {"startedAt":110})
    settle_result(row, event(2, 120, "tool/result"), [{"text":"started background job one"}], False)
    assert row["status"] == "running" and row["background"]
    job_event(row, "job/settled", {"finishedAt":190, "status":"completed", "detail":"exit code: 5"})
    assert row["status"] == "failed" and row["end"] == 190 and row["exit"] == 5
    files = file_operations("grep", fixture["args"], event(3, 150, "tool/result"), False, fixture["meta"])
    assert files[1]["hits"] == 2 and files[0]["detail"] == "abc (*.py)"
    edit = file_operations("edit", {"file_path":"a.py","new_string":"a\nb\n","old_string":"x"},
                           event(4, 190,"tool/result"), False)
    assert edit[0]["added"] == 2 and edit[0]["removed"] == 1
    timeline_events = [
        event(0,100,"tool/call", callId="job-call", name="pwsh", arguments={"command":"Get-Date"}),
        event(1,110,"job/registered", toolCall={"callId":"job-call"}, startedAt=110),
        dict(event(2,120,"tool/result", message=dict(role="tool", content=[dict(type="text",
             text="started background job one")], source=dict(callId="job-call"))), surfaceOp="append"),
        event(3,190,"job/settled", toolCall={"callId":"job-call"}, finishedAt=190, status="completed", detail="exit code: 5"),
        event(4,200,"tool/call", callId="outer", name="run_code", arguments={"code":"test()", "description":"check"}),
        event(5,210,"tool/ptc-dispatch-start", rootCallId="outer", subCallId="nested", name="write",
              arguments={"file_path":"a.py","content":"one\ntwo"}),
        event(6,240,"tool/ptc-dispatch", rootCallId="outer", subCallId="nested", name="write",
              arguments={"file_path":"a.py","content":"one\ntwo"}),
        dict(event(7,250,"tool/result", message=dict(role="tool", content=[], source=dict(callId="outer"))),
             surfaceOp="append"),
    ]
    observation = SimpleNamespace(events=timeline_events, inheritedEventCount=0, cursor=7,
        source="live", header=SimpleNamespace(id="session", createdAt=100, version=4), projections={})
    timeline = Timeline(observation, AbortController().signal)
    assert timeline.command_stats()["failed"] == 1 and timeline.command_stats()["bg"] == 1
    assert timeline.files == [dict(seq=6,time=240,tool="write",kind="write",err=False,added=2,
                                   removed=0,path="a.py",parent=7,program="check")]
    messages = [
        dict(event(0, 100, "user/message", role="user", content=[dict(type="text", text="Question")]),
             surfaceOp="append"),
        dict(event(1, 101, "assistant/message", stream=[], message=dict(role="assistant", content=[
            dict(type="reasoning", text="Reasoning"), dict(type="text", text="Answer")])),
             surfaceOp="append"),
        dict(event(2, 102, "user/message", role="user", content=[dict(type="text", text="Summary")]),
             surfaceOp=dict(op="replace", startSeq=0, endSeq=1)),
    ]
    observation.events = messages[:2]
    observation.cursor = 1
    timeline = Timeline(observation, AbortController().signal)
    before = timeline.current()
    assert before["assistant"] > 0 and before["assistantAnswerTokens"] > 0 and before["assistantReasoning"] > 0
    timeline.fold(messages[2], True)
    after = timeline.current()
    assert after == timeline.current(timeline.nodes)
    assert after["total"] == after["user"] > 0
    assert all(after[key] == 0 for key in ("assistant", "assistantReasoning", "assistantAnswerTokens", "assistantCallTokens"))
    assert [node["seq"] for node in timeline.archive] == [0, 1]
    assert before["assistant"] > 0  # A previously captured request keeps its totals.
    observation = SimpleNamespace(events=fixture["fleet"], inheritedEventCount=0)
    fleet, members = fleet_detail(observation)
    assert fleet["messages"][0]["structured"] == '{"ok":true}'
    assert fleet["messages"][1]["from"] == "child"
    assert members[0]["description"] == "Reviewer"
    previews = ImagePreviews()
    source = workspace / "opaque-object"
    source.write_bytes(b"synthetic attachment")
    ref = {"attachmentId": "digest", "name":"unsafe\\..\\label.png", "mediaType":"image/png"}
    assert referenced_attachment([event(1,100,"user/message", content=[{"type":"image","attachment":ref}])],
                                 "missing") is None
    assert referenced_attachment([event(1,100,"user/message", content=[{"type":"image","attachment":ref}])],
                                 "digest") == ("image", ref)
    alias = Path(previews.path(str(source), ref))
    assert alias.suffix == ".png" and alias.read_bytes() == source.read_bytes()
    assert Path(previews.path(str(source), ref)) == alias
    previews.close()
    assert not alias.exists() and source.is_file()
    asyncio.run(check_network(workspace, fixture))
    return dict(prices=wanted_prices, files=files, fleet=fleet)


if __name__ == "__main__":
    output = Path(sys.argv[2])
    fixture = json.loads((Path(__file__).with_suffix(".json")).read_text(encoding="utf-8"))
    print(json.dumps(cases(output, fixture), ensure_ascii=True))
