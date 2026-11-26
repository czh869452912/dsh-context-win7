import argparse
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TARGET = "38a6a5c965aa99ab525161efb7cc5cf1fe62fced"


def write(path, content):
    with (ROOT / path).open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(content)


def render(value):
    return json.dumps(value, indent=2, ensure_ascii=True) + "\n"


def codec(name, kind):
    return dict(mode="strict", typeSymbol="dsh-context-win7#" + name, schema=dict(type=kind))


def invocation(name, param, wire, kind):
    return dict(id="dsh-context-win7#contextWin7." + name, service="contextWin7",
                namespace="contextWin7", method=name, invocation=dict(kind="direct"),
                parameters=[dict(name=param, wire=wire, source="json", codec=codec(
                    "SessionId" if kind == "string" else "Days", kind))],
                result=codec("JsonText", "string"), cancellation=dict(parameter="signal"))


def build():
    manifest = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    name = manifest["name"]
    contract = dict(package=name, face="host", schemas=[], model=dict(services=[], events=[], objects=[]),
                    invocations=[invocation("snapshot", "session_id", "sessionId", "string"),
                                 invocation("fleet", "session_id", "sessionId", "string"),
                                 invocation("overview", "days", "days", "number")])
    write("remote/contract.json", render(contract))
    source = (ROOT / "src/client.js").read_text(encoding="utf-8")
    bundle = ('window.__ModuleLoader__.load({id: ' + json.dumps(name) + ', factory: function(require) {\n'
              'var module = {exports: {}}; var exports = module.exports;\nvar React = require("react");\n'
              'var CONTRACT = ' + render(contract).strip() + ';\n' + source + '\nreturn module.exports;\n}});\n')
    write("client/client.js", bundle)
    artifacts = ["client/client.js", "remote/contract.json", "remote/typert.py"]
    manifest["exports"] = {"./client": "./client/client.js", "./typert": "./remote/typert.py"}
    manifest["dsh"]["client"] = dict(platform="web", inject=[], external=["react"])
    manifest["dsh"]["webArtifacts"] = dict(formatVersion=1, targetUpstream=TARGET,
        files={path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in artifacts})
    manifest["dsh"]["release"]["files"] = ["package.json", "cordis.patch.yml", "README.md", "LICENSE",
        "python/context_win7/__init__.py", "python/context_win7/insights.py", "python/context_win7/plugin.py",
        "scripts/build_client.py", "src/client.js"] + artifacts
    write("package.json", render(manifest))


if __name__ == "__main__":
    argparse.ArgumentParser(description="Build the Win7 Cordis browser package.").parse_args()
    build()
