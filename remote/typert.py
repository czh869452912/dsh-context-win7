import json
from pathlib import Path

from dsh.plugin_api import JsonSchemaCodec


TYPERT = json.loads(Path(__file__).with_name("contract.json").read_text(encoding="utf-8"))
for invocation in TYPERT["invocations"]:
    for codec in [parameter["codec"] for parameter in invocation["parameters"]] + [invocation["result"]]:
        codec["schema"] = JsonSchemaCodec(codec["schema"])
