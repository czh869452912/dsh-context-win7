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
        archive = output / "dsh-context-win7.zip"
        assert run_plugin("web", ["pack", str(ROOT), str(archive)]) == 0
        assert run_plugin("web", ["add", str(archive)]) == 0
    elif phase == "removed":
        assert run_plugin("web", ["remove", "dsh-context-win7"]) == 0
    runtime = await run_profile(dict(profile="web", dshHome=os.environ["DSH_HOME"],
                                     args=["--no-open", "--port", "0"], waitForExit=False))
    try:
        ctx = runtime["ctx"]
        service = ctx.get("contextWin7")
        graph = ctx.get("clientModules").graph()
        assert any(row["id"] == "dsh-context-win7" for row in graph["entries"]) == (phase != "removed")
        if phase == "removed":
            assert service is None
            return
        assert service is not None
        module = sys.modules[service.__class__.__module__].__file__
        assert os.path.commonpath([module, os.environ["DSH_HOME"]]) == os.environ["DSH_HOME"], module
        signal = AbortController().signal
        if phase == "fresh":
            await ctx.sessionController.create(dict(sessionId="context-port-a", cwd=str(output), agentPreset="minimal"))
            await ctx.sessionController.rename(dict(sessionId="context-port-a", title="Win7 Context Fixture"))
            agent = ctx.agents.get("context-port-a")
            agent.session.append("user/message", dict(role="user", id="context-test-user", source=dict(kind="user"),
                content=[dict(type="text", text="上下文观察 — sample user message")]), surface_op="append")
            await agent.session.flush()
        snapshot = json.loads(await service.snapshot("context-port-a", signal))
        assert snapshot["title"] == "Win7 Context Fixture", snapshot
        assert snapshot["composition"]["user"] > 0, snapshot
        fleet = json.loads(await service.fleet("context-port-a", signal))
        assert fleet[0]["id"] == "context-port-a" and fleet[0]["relation"] == "self", fleet
        overview = json.loads(await service.overview(7, signal))
        assert any(row["title"] == "Win7 Context Fixture" for row in overview["sessions"]), overview
        if phase == "cold":
            assert fleet[0]["live"] is False, fleet
            print("PASS cold snapshot, overview and fleet", flush=True)
            return
        command = await ctx.get("commands").execute(agent, "/context", signal=signal)
        assert command.result["kind"] == "success", command
        assert "Estimated composition" in command.result["text"], command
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
