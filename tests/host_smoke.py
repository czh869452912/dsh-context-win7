import argparse
import asyncio
import binascii
import struct
import zlib
import json
import os
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PARSER = argparse.ArgumentParser()
PARSER.add_argument("--host", required=True, type=Path)
PARSER.add_argument("--workspace", required=True, type=Path)
PARSER.add_argument("--phase", choices=("fresh", "cold", "removed"), required=True)
PARSER.add_argument("--archive", type=Path, help="test this already packed ZIP in the fresh phase")
PARSER.add_argument("--upgrade-from", type=Path, help="install an older dsh-context ZIP and exercise upgrade and rollback")
PARSER.add_argument("--turns", type=int, default=1, help="initial synthetic turn count (1 to 250)")
PARSER.add_argument("--serve-cold", action="store_true", help="hold a restarted profile for a read-only browser pass")
OPTIONS = PARSER.parse_args()
if not 1 <= OPTIONS.turns <= 250:
    PARSER.error("--turns must be between 1 and 250")
sys.path.insert(0, str(OPTIONS.host.resolve()))
os.environ.update(DSH_HOME=str(OPTIONS.workspace.resolve() / "测试 profile"), DSH_TELEMETRY_MODE="DISABLED")

from apps.cli.plugin import resolve_profile_dir, run_plugin
from dsh.boot.python_plugin_versions import versions
from dsh.boot.profile_boot import run_profile
from dsh.core.abort import AbortController


def sample_png():
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", binascii.crc32(name+data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\x11\x22\x33")) + chunk(b"IEND", b""))


async def append_turn(session, turn, ref):
    question = "上下文观察 — sample user message" if turn == 1 else "Live update %d" % turn
    answer = "Synthetic context answer" if turn == 1 else "Updated context answer %d" % turn
    content = [dict(type="text", text=question)]
    if turn == 1:
        content.append(dict(type="image", attachment=ref))
    session.append("turn/start", dict(turn=turn))
    session.append("user/message", dict(role="user", id="context-test-user-%d" % turn,
                   source=dict(kind="user"), content=content), surface_op="append")
    session.append("step/start", dict(turn=turn, step=1))
    if turn == 1:
        session.append("request/header", dict(reason="initial", header=dict(
            config=dict(provider="fixture", model="test-model"))))
    session.append("request/context", dict(turn=turn, step=1, provider="fixture",
                   model="test-model", contextWindow=8192))
    usage = dict(inputTokens=10, cacheReadTokens=3, outputTokens=2, totalTokens=15)
    chunks = (dict(type="block-start", index=0, blockType="text"),
              dict(type="text-delta", index=0, text=answer),
              dict(type="block-end", index=0, block=dict(type="text", text=answer)),
              dict(type="usage", usage=usage), dict(type="finish", reason=dict(kind="stop")))
    session.append_assistant_message(dict(id="context-test-assistant-%d" % turn, role="assistant",
        source=dict(kind="model", provider="fixture", model="test-model"),
        content=[dict(type="text", text=answer)]), turn=turn, step=1, usage=usage,
        stream=[dict(type="chunk", time=session.events[-1]["time"], chunk=chunk) for chunk in chunks])
    session.append("step/end", dict(turn=turn, step=1))
    session.append("turn/end", dict(turn=turn, reason=dict(kind="completed")))
    await session.flush()


def install_candidate(output):
    def package_version(path):
        with zipfile.ZipFile(path) as bundle:
            return json.loads(bundle.read("package.json").decode("utf-8"))["version"]

    def active():
        record = versions(resolve_profile_dir("web"), "dsh-context")
        return next(row["version"] for row in record["versions"] if row["current"])

    archive = OPTIONS.archive
    if archive is None:
        archive = output / "dsh-context.zip"
        assert run_plugin("web", ["pack", str(ROOT), str(archive)]) == 0
    if OPTIONS.upgrade_from is None:
        assert run_plugin("web", ["add", str(archive)]) == 0
    else:
        previous = package_version(OPTIONS.upgrade_from)
        assert run_plugin("web", ["add", str(OPTIONS.upgrade_from)]) == 0
        assert active() == previous
        assert run_plugin("web", ["upgrade", str(archive)]) == 0
        assert active() == package_version(archive)
        assert run_plugin("web", ["rollback", "dsh-context"]) == 0
        assert active() == previous
        assert run_plugin("web", ["upgrade", str(archive)]) == 0
        print("PASS upgrade, rollback, re-upgrade", previous, active(), flush=True)
    assert active() == package_version(archive)


async def main():
    phase = OPTIONS.phase
    output = OPTIONS.workspace.resolve()
    if phase == "fresh":
        install_candidate(output)
    elif phase == "removed":
        assert run_plugin("web", ["remove", "dsh-context"]) == 0
    runtime = await run_profile(dict(profile="web", dshHome=os.environ["DSH_HOME"],
                                     args=["--no-open", "--port", "0"], waitForExit=False))
    alias = None
    try:
        ctx = runtime["ctx"]
        service = ctx.get("contextWin7")
        graph = ctx.get("clientModules").graph()
        assert any(row["id"] == "dsh-context" for row in graph["entries"]) == (phase != "removed")
        if phase == "removed":
            assert service is None
            assert "/api/dsh-context/facts" not in ctx.get("connection").fetch_routes
            print("PASS uninstall removed client and routes", flush=True)
            return
        assert service is not None
        module = sys.modules[service.__class__.__module__].__file__
        assert os.path.commonpath([module, os.environ["DSH_HOME"]]) == os.environ["DSH_HOME"], module
        signal = AbortController().signal
        service.prices.value = {"fixture": {"test-model": (dict(hit=1, miss=2, write=2, out=4), "")}}
        service.prices.expires = float("inf")
        service.recommendations.expires = float("inf")
        ref_path = output / "image-ref.json"
        if phase == "fresh":
            await ctx.sessionController.create(dict(sessionId="context-port-a", cwd=str(output), agentPreset="minimal"))
            await ctx.sessionController.rename(dict(sessionId="context-port-a", title="Win7 Context Fixture"))
            agent = ctx.agents.get("context-port-a")
            ref = await ctx.get("attachments").saveImage(dict(data=sample_png(), mediaType="image/png"))
            ref_path.write_text(json.dumps(ref), encoding="utf-8")
            for turn in range(1, OPTIONS.turns+1):
                await append_turn(agent.session, turn, ref)
            (output / "initial-turns").write_text(str(OPTIONS.turns), encoding="utf-8")
            (output / "events.json").write_text(json.dumps(agent.session.events, ensure_ascii=True), encoding="utf-8")
        async def call(route, body):
            reply = await service.fetch(route, dict(signal=signal, body=json.dumps(body)))
            value = json.loads(reply["body"])
            assert value["ok"], value
            return value["value"]
        identity = dict(sessionId="context-port-a")
        ref = json.loads(ref_path.read_text(encoding="utf-8"))
        image = dict(identity, attachmentId=ref["attachmentId"])
        original = await ctx.sessionController.attachment(dict(identity, attachment=ref))
        assert original["attachment"] == ref and binascii.a2b_base64(original["data"]) == sample_png()
        assert await call("attachment", dict(image, part="imageRef")) == {"mediaType": "image/png"}
        assert await call("attachment", dict(identity, part="imageRef", attachmentId="absent")) is None
        preview = await call("attachment", image)
        alias = Path(preview["path"])
        source = Path(ctx.get("attachments").imageHostPath(ref))
        assert alias.suffix == ".png" and alias.read_bytes() == source.read_bytes()
        assert (await call("attachment", image))["path"] == str(alias)
        assert await call("attachment", dict(identity, attachmentId="unreferenced")) is None
        snapshot = await call("facts", dict(identity, parts=["head", "nodes", "stats"]))
        assert snapshot["parts"]["head"]["current"]["user"] > 0, snapshot
        assert snapshot["parts"]["nodes"]["nodes"][0]["text"] == "上下文观察 — sample user message"
        assert snapshot["live"] == (phase == "fresh"), snapshot
        fleet = await call("fleet", dict(identity, summary=True))
        assert fleet["rootId"] == "context-port-a" and fleet["detail"]["initialPrompt"], fleet
        batch = await call("fleet", dict(batch=dict(ids=["context-port-a", "absent"], mode="history", rootId="context-port-a")))
        assert list(batch["rows"]) == ["context-port-a"] and batch["missing"] == ["absent"], batch
        overview = await call("overview", dict(part="page", scope=dict(range="7d")))
        assert any(row["title"] == "Win7 Context Fixture" for row in overview["page"]["items"]), overview
        history = await call("history", dict(identity, part="nodes", limit=1))
        assert history["rows"][-1]["cat"] == "assistant", history
        detail = await call("detail", identity)
        assert detail["requests"][0]["user"] > 0
        initial = int((output / "initial-turns").read_text(encoding="utf-8"))
        turns = initial + len(list(output.glob("advance-*.flag")))
        assert len(detail["requests"]) == turns
        assert abs(detail["head"]["costRead"]["usd"] - 0.000031 * turns) < 1e-12
        assert abs(overview["page"]["items"][0]["costUsd"] - 0.000031 * turns) < 1e-12
        recent = await call("facts", dict(identity, parts=["recent", "brief", "series", "systemArchive"],
                                          window=dict(requestsTail=1)))
        assert len(recent["parts"]["series"]) == len(recent["parts"]["recent"]["requests"]) == 1
        assert recent["parts"]["brief"][0]["response"]["text"] == history["rows"][-1]["text"]
        assert (await call("detail", dict(identity, head=True))) == dict(rev=detail["rev"], head=detail["head"])
        compact = await call("snapshot", {})
        activities = compact["context-port-a"]["contextActivity"]["days"]
        (output / ("activity-" + phase + ".json")).write_text(json.dumps(dict(days=activities)), encoding="utf-8")
        assert sum(day["tokens"] for day in activities.values()) == 15 * turns
        assert detail["rev"] == detail["head"]["detailRev"] == 3 * turns
        assert compact["context-port-a"]["contextTimeline"]["counts"] == dict(turns=turns, steps=turns)
        assert not {"requests", "nodes"}.intersection(compact["context-port-a"]["contextTimeline"])
        only = dict(ids=["context-port-a", "absent"])
        response = await service.fetch("snapshot", dict(signal=signal, body=json.dumps(only)))
        selected = json.loads(response["body"])
        assert list(selected["value"]) == ["context-port-a"]
        response = await service.fetch("snapshot", dict(signal=signal,
            body=json.dumps(dict(only, revision=selected["revision"]))))
        unchanged = json.loads(response["body"])
        assert unchanged["unchanged"] and unchanged["value"] == {}
        assert (await call("version", {}))["current"] == "0.97.0"
        (output / ("detail-" + phase + ".json")).write_text(json.dumps(detail, ensure_ascii=True), encoding="utf-8")
        if phase == "cold":
            expected = json.loads((output / "latest.json").read_text(encoding="utf-8"))
            for key in ("requests", "nodes", "events", "spans", "rev"):
                assert detail[key] == expected[key], key
            assert detail.get("systemArchive") == expected.get("systemArchive")
            print("PASS cold facts, history, overview and Fleet", flush=True)
            if not OPTIONS.serve_cold:
                return
        else:
            latest = output / "latest.json"
            latest.write_text(json.dumps(detail), encoding="utf-8")
            registry = ctx.get("sessionProjections")
            keys = ("contextTimeline", "contextActivity")
            assert not registry.summaryKeys().intersection(keys)
            first = registry.snapshot(agent.session, keys)["values"]
            assert first["contextTimeline"] == detail["head"]
            assert first["contextActivity"]["days"] == activities
        ready = output / "ready.json"
        try:
            url = ctx.connection.authenticated_url("http://127.0.0.1:%d" % ctx.webServer.port)
            ready.write_text(json.dumps(dict(url=url, attachmentId=ref["attachmentId"],
                                             cold=phase == "cold")), encoding="utf-8")
            print("READY", flush=True)
            deadline = asyncio.get_running_loop().time() + 300
            until = output / ("stop-cold" if phase == "cold" else "stop")
            while not until.exists():
                assert asyncio.get_running_loop().time() < deadline, "browser verification deadline"
                if phase == "fresh" and (output / ("advance-%d.flag" % (turns+1))).exists():
                    turns += 1
                    await append_turn(agent.session, turns, ref)
                    current = registry.snapshot(agent.session, keys)["values"]
                    detail = await call("detail", identity)
                    assert current["contextTimeline"] == detail["head"]
                    assert current["contextTimeline"]["counts"]["turns"] == turns
                    assert first["contextTimeline"]["counts"]["turns"] == initial
                    assert abs(first["contextTimeline"]["costRead"]["usd"] - 0.000031 * initial) < 1e-12
                    latest.write_text(json.dumps(detail), encoding="utf-8")
                    print("PASS incremental live projection at turn", turns, flush=True)
                await asyncio.sleep(0.1)
        finally:
            ready.unlink(missing_ok=True)
    finally:
        runtime["shutdown"].shutdown(0)
        await asyncio.wait_for(runtime["shutdown"].wait(), 30)
        if alias is not None:
            assert not alias.exists(), alias


if __name__ == "__main__":
    asyncio.run(main())
