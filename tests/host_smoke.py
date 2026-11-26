import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
PARSER = argparse.ArgumentParser()
PARSER.add_argument("--host", required=True, type=Path)
PARSER.add_argument("--workspace", required=True, type=Path)
PARSER.add_argument("--phase", choices=("fresh", "cold", "removed"), required=True)
OPTIONS = PARSER.parse_args()
sys.path.insert(0, str(OPTIONS.host.resolve()))
os.environ.update(DSH_HOME=str(OPTIONS.workspace.resolve() / "测试 profile"), DSH_TELEMETRY_MODE="DISABLED")

from apps.cli.plugin import run_plugin
from dsh.boot.profile_boot import run_profile
from dsh.core.abort import AbortController


async def main():
    phase = OPTIONS.phase
    output = OPTIONS.workspace.resolve()
    if phase == "fresh":
        archive = output / "dsh-context.zip"
        assert run_plugin("web", ["pack", str(ROOT), str(archive)]) == 0
        assert run_plugin("web", ["add", str(archive)]) == 0
    elif phase == "removed":
        assert run_plugin("web", ["remove", "dsh-context"]) == 0
    runtime = await run_profile(dict(profile="web", dshHome=os.environ["DSH_HOME"],
                                     args=["--no-open", "--port", "0"], waitForExit=False))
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
        if phase == "fresh":
            await ctx.sessionController.create(dict(sessionId="context-port-a", cwd=str(output), agentPreset="minimal"))
            await ctx.sessionController.rename(dict(sessionId="context-port-a", title="Win7 Context Fixture"))
            agent = ctx.agents.get("context-port-a")
            agent.session.append("turn/start", dict(turn=1))
            agent.session.append("user/message", dict(role="user", id="context-test-user", source=dict(kind="user"),
                content=[dict(type="text", text="上下文观察 — sample user message")]), surface_op="append")
            agent.session.append("step/start", dict(turn=1, step=1))
            agent.session.append("request/context", dict(turn=1, step=1, provider="fixture", model="test-model", contextWindow=8192))
            agent.session.append_assistant_message(dict(id="context-test-assistant", role="assistant",
                source=dict(kind="model", provider="fixture", model="test-model"),
                content=[dict(type="text", text="Synthetic context answer")]), turn=1, step=1,
                stream=[dict(type="chunk", time=agent.session.events[-1]["time"], chunk=chunk) for chunk in (
                    dict(type="block-start", index=0, blockType="text"),
                    dict(type="text-delta", index=0, text="Synthetic context answer"),
                    dict(type="block-end", index=0, block=dict(type="text", text="Synthetic context answer")),
                    dict(type="finish", reason=dict(kind="stop")))])
            agent.session.append("step/end", dict(turn=1, step=1))
            agent.session.append("turn/end", dict(turn=1, reason=dict(kind="completed")))
            await agent.session.flush()
            (output / "events.json").write_text(json.dumps(agent.session.events, ensure_ascii=True), encoding="utf-8")
        async def call(route, body):
            reply = await service.fetch(route, dict(signal=signal, body=json.dumps(body)))
            value = json.loads(reply["body"])
            assert value["ok"], value
            return value["value"]
        identity = dict(sessionId="context-port-a")
        snapshot = await call("facts", dict(identity, parts=["head", "nodes", "stats"]))
        assert snapshot["parts"]["head"]["current"]["user"] > 0, snapshot
        assert snapshot["parts"]["nodes"]["nodes"][0]["text"] == "上下文观察 — sample user message"
        assert snapshot["live"] == (phase == "fresh"), snapshot
        fleet = await call("fleet", dict(identity, summary=True))
        assert fleet["rootId"] == "context-port-a" and fleet["detail"]["initialPrompt"], fleet
        overview = await call("overview", dict(part="page", scope=dict(range="7d")))
        assert any(row["title"] == "Win7 Context Fixture" for row in overview["page"]["items"]), overview
        history = await call("history", dict(identity, part="nodes", limit=1))
        assert history["rows"][-1]["cat"] == "assistant", history
        detail = await call("detail", identity)
        assert detail["requests"][0]["user"] > 0
        (output / ("detail-" + phase + ".json")).write_text(json.dumps(detail, ensure_ascii=True), encoding="utf-8")
        if phase == "cold":
            print("PASS cold facts, history, overview and Fleet", flush=True)
            return
        ready = output / "ready.json"
        try:
            url = ctx.connection.authenticated_url("http://127.0.0.1:%d" % ctx.webServer.port)
            ready.write_text(json.dumps(dict(url=url)), encoding="utf-8")
            print("READY", flush=True)
            deadline = asyncio.get_running_loop().time() + 300
            while not (output / "stop").exists():
                assert asyncio.get_running_loop().time() < deadline, "browser verification deadline"
                await asyncio.sleep(0.1)
        finally:
            ready.unlink(missing_ok=True)
    finally:
        runtime["shutdown"].shutdown(0)
        await asyncio.wait_for(runtime["shutdown"].wait(), 30)


if __name__ == "__main__":
    asyncio.run(main())
