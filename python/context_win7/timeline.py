"""Wire fields used by the original Context timeline, facts and history clients."""
from collections import Counter
from dsh.core.session.current_surface import deriveEventMessage
from dsh.llm.deepseek_image_pricing_current import deepSeekImageTokens
from dsh.llm.token_meter_current import estimate_message
from dsh.llm.token_estimate import estimate_content, estimate_tools_tokens
from dsh.llm.token_projections_current import usage_of
import json
from datetime import datetime


CATEGORIES = dict(zip(("user/message", "developer/message", "assistant/message", "tool/result"),
                      ("user", "inject", "assistant", "tool")))
COUNT_KEYS = ("system", "tools", "user", "inject", "skill", "assistant", "tool")
SHELL = {"bash", "pwsh", "shell", "run_code"}
MILESTONES = {"compaction/summary": "compaction", "compaction/prune": "prune",
              "developer/message": "inject", "agent/model": "model", "subagent/catalog": "agent"}
LIMIT = 256


def day_key(stamp):
    return datetime.fromtimestamp(stamp / 1000).date().isoformat()


def text_of(message):
    return "\n".join(block["text"] for block in message.get("content", [])
                     if block.get("type") == "text")


def usage_fields(usage):
    return Counter(input=usage["inputTokens"], cacheRead=usage.get("cacheReadTokens", 0),
                   cacheWrite=usage.get("cacheWriteTokens", 0), output=usage["outputTokens"])


def args_of(data):
    arguments = data.get("arguments", {})
    try:
        if isinstance(arguments, str):
            arguments = json.loads(arguments)
    except ValueError:
        return {}
    return arguments if isinstance(arguments, dict) else {}


def header_record(event):
    definitions = event["data"]["header"].get("tools", [])
    tools = [dict(name=tool.get("name", ""), tokens=estimate_tools_tokens(dict(tools=[tool])))
             for tool in definitions]
    return dict(seq=event["seq"], time=event["time"], tools=tools)


def window(items, size):
    return items[-size:]


class Timeline:
    def __init__(self, observation, signal):
        self.header = observation.header
        self.live = observation.source == "live"
        self.rev = observation.cursor + 1
        self.stats = (observation.projections or {}).get("values", {})
        self.nodes, self.archive, self.systems, self.headers = [], [], [], []
        self.requests, self.events, self.files, self.commands, self.spans = [], [], [], [], []
        self.activity, self.turns = {}, set()
        self.tools, self.skills, self.programs = Counter(), Counter(), Counter()
        self.title = self.header.id
        self.updated = self.header.createdAt
        self.last_user = ""
        self.human_inputs = self.answers = self.images = 0
        self.config, self.cost = {}, {}
        self.context_window = self.output_limit = None
        self.tools_tokens = 0
        self._command_calls, self._step_start = {}, {}
        self._last_request, self._last_usage = None, None
        self.version = self.header.version
        for index, event in enumerate(observation.events):
            if index % 128 == 0:
                signal.throwIfAborted()
            self.fold(event, event["seq"] >= observation.inheritedEventCount)

    def current(self, nodes=None, system=None, header=None):
        nodes = self.nodes if nodes is None else nodes
        totals = dict.fromkeys(COUNT_KEYS, 0)
        for node in nodes:
            totals[node["cat"]] += node["tokens"]
        for field in ("reasoning", "answerTokens", "callTokens"):
            totals["assistant" + field[0].upper() + field[1:]] = sum(
                node.get(field, 0) for node in nodes if node["cat"] == "assistant")
        if system is None and self.systems:
            system = self.systems[-1]
        if header is None and self.headers:
            header = self.headers[-1]
        totals["system"] = system["tokens"] if system else 0
        totals["tools"] = header.get("toolsTokens", 0) if header else 0
        totals["total"] = sum(totals[key] for key in COUNT_KEYS)
        return totals

    def message(self, event, own):
        kind, data, seq, when = event["type"], event["data"], event["seq"], event["time"]
        message = deriveEventMessage(event, format_version=self.version)
        if message is None:
            return
        text, tokens = text_of(message), estimate_message(message)
        if kind == "system/message":
            self.systems.append(dict(seq=seq, tokens=tokens, text=text[:12000]))
            return
        category = CATEGORIES[kind]
        node = dict(seq=seq, time=when, cat=category, tokens=tokens, text=text[:4000])
        if category == "assistant":
            blocks = message.get("content", [])
            node.update(reasoning=estimate_content([b for b in blocks if b["type"] == "reasoning"]),
                        answerTokens=estimate_content([b for b in blocks if b["type"] == "text"]),
                        callTokens=estimate_content([b for b in blocks if b["type"] == "tool-call"]))
            node["calls"] = [b["name"] for b in blocks if b["type"] == "tool-call"]
            if own and text.strip():
                self.answers += 1
        if category == "user" and own:
            self.last_user = text[:500]
            self.human_inputs += 1
        if category == "tool":
            node["err"] = bool(message.get("isError"))
            tool = self._command_calls.get(data.get("callId"))
            if tool:
                if "fileOp" in tool:
                    tool["fileOp"]["err"] = node["err"]
                node["tool"] = tool["tool"]
                if tool in self.commands:
                    tool.update(resultSeq=seq, end=when, err=node["err"],
                                status="failed" if node["err"] else "completed", outChars=len(text))
        images = sum(block["type"] == "image" for block in message.get("content", []))
        for block in message.get("content", []):
            ref = block.get("attachment", {})
            width, height = ref.get("width"), ref.get("height")
            if block["type"] == "image" and isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
                try:
                    node["tokens"] += deepSeekImageTokens(width, height) + 4 - estimate_content([block])
                except ValueError:
                    pass
        if images:
            node["imgs"] = images
        operation = event["surfaceOp"]
        if operation == "append":
            self.nodes.append(node)
        else:
            start, end = operation["startSeq"], operation["endSeq"]
            selected = [index for index, item in enumerate(self.nodes) if start <= item["seq"] <= end]
            if selected:
                first, last = selected[0], selected[-1] + 1
                self.archive.extend(dict(item, gone=seq) for item in self.nodes[first:last])
                self.nodes[first:last] = [node]
            else:
                self.nodes.append(node)

    def day(self, when):
        return self.activity.setdefault(day_key(when), dict(usage=Counter(), turns=0,
            requests=0, toolCalls=0, skills=Counter(), tools=Counter(), cmds=Counter()))

    def fold(self, event, own):
        kind, data, seq, when = event["type"], event["data"], event["seq"], event["time"]
        self.updated = max(self.updated, when)
        if kind == "request/header":
            header = data["header"]
            self.config = header["config"]
            self.tools_tokens = estimate_tools_tokens(header)
            self.headers.append(dict(header_record(event), toolsTokens=self.tools_tokens,
                                     systemTokens=self.systems[-1]["tokens"] if self.systems else 0))
            self.output_limit = self.config.get("maxTokens", self.output_limit)
        elif kind == "request/context":
            self.config = dict(self.config, **{name: data[name] for name in ("provider", "model") if name in data})
            self.context_window = data.get("contextWindow")
            self.output_limit = data.get("maxOutputTokens", self.output_limit)
        if kind == "assistant/message":
            self.request(event, own)
        elif kind == "assistant/attempt":
            self.request(event, own)
        elif kind == "llm/retry-started":
            self._last_usage = None
        if kind in ("system/message", *CATEGORIES) and "surfaceOp" in event:
            self.message(event, own)
        if not own:
            return
        if kind == "session/title":
            self.title = data["title"]
        elif kind == "turn/start":
            self.turns.add(data.get("turn"))
            self.day(when)["turns"] += 1
        elif kind == "step/start":
            self._step_start[(data.get("turn"), data.get("step"))] = when
            self._last_request = self.current()
        elif kind == "step/end":
            key = (data.get("turn"), data.get("step"))
            started = self._step_start.pop(key, None)
            if started is not None and self.requests:
                last = self.requests[-1]
                if (last.get("turn"), last.get("step")) == key:
                    last["activeMs"] = max(0, when-started)
        elif kind in ("tool/call", "tool/ptc-dispatch-start"):
            self.tool_call(data, seq, when)
        if kind in MILESTONES:
            row = dict(seq=seq, time=when, kind=MILESTONES[kind])
            for source, target in (("name", "name"), ("shadowedTokenCount", "tokens"),
                                   ("turn", "turn"), ("step", "step")):
                if source in data:
                    row[target] = data[source]
            self.events.append(row)

    def request(self, event, own):
        data, seq, when = event["data"], event["seq"], event["time"]
        key = (data.get("turn"), data.get("step"))
        started = self._step_start.get(key, when)
        usage = usage_of(event)
        if usage is None and event["type"] != "assistant/message":
            return
        buckets = usage_fields(usage) if usage is not None else Counter()
        if own:
            daily = self.day(started)
            if self._last_usage and self._last_usage[0] == key:
                _, previous, old_day = self._last_usage
                old_day["usage"].subtract(previous)
                if self.requests:
                    self.requests.pop()
            else:
                daily["requests"] += 1
            daily["usage"].update(buckets)
            self._last_usage = key, buckets, daily
        current = self._last_request or self.current()
        row = {name: current[name] for name in COUNT_KEYS}
        prompt = buckets["input"] + buckets["cacheRead"] + buckets["cacheWrite"]
        row.update(seq=seq, time=when, total=current["total"], activeMs=max(0, when-started))
        if usage is not None:
            row.update(prompt=prompt, cacheRead=buckets["cacheRead"], output=buckets["output"])
        row.update({name: data[name] for name in ("turn", "step") if name in data})
        self.requests.append(row)
        if own:
            self.spans.append(dict(start=started, end=when, kind="ttft"))

    def tool_call(self, data, seq, when):
        name = data.get("name")
        if not isinstance(name, str):
            return
        value = self.day(when)
        self.tools[name] += 1
        value["tools"][name] += 1
        value["toolCalls"] += 1
        args = args_of(data)
        if name == "skill" and isinstance(args.get("name"), str):
            skill = args["name"]
            self.skills[skill] += 1
            value["skills"][skill] += 1
        call = dict(seq=seq, time=when, start=when, tool=name, status="running", err=False)
        self._command_calls[data.get("callId", data.get("subCallId"))] = call
        file_kind = {"read_file":"read", "write_file":"write", "edit_file":"write",
                     "str_replace_editor":"write", "apply_patch":"write", "grep":"search",
                     "glob":"search", "fs_search":"search"}.get(name)
        path = args.get("path", args.get("file_path"))
        if file_kind and isinstance(path, str):
            if name == "str_replace_editor" and args.get("command") == "view":
                file_kind = "read"
            operation = dict(seq=seq, time=when, tool=name, path=path[:4000], kind=file_kind,
                             err=False, added=0, removed=0)
            call["fileOp"] = operation
            self.files.append(operation)
        command = args.get("command", args.get("code"))
        if name in SHELL and isinstance(command, str):
            program = command.strip().split(None, 1)[0][:80] if command.strip() else name
            self.programs[program] += 1
            value["cmds"][program] += 1
            call["cmd"] = command[:4000]
            self.commands.append(call)

    def head(self):
        event_counts = Counter(event["kind"] for event in self.events)
        result = dict(ok=True, current=self.current(), detailRev=self.rev, requests=[], events=[],
                      nodes=[], archive=[], droppedNodes=0, toolCalls=sum(self.tools.values()),
                      toolTally=dict(self.tools), programTally=dict(self.programs), lastUser=self.last_user,
                      humanInputs=self.human_inputs, answers=self.answers, systems=window(self.systems, 20),
                      images=sum(node.get("imgs", 0) for node in self.nodes),
                      counts=dict(turns=len(self.turns), steps=len(self.requests), events=len(self.events),
                                  injects=event_counts["inject"], compactions=event_counts["compaction"],
                                  prunes=event_counts["prune"], modelSwitches=event_counts["model"],
                                  skills=len(self.skills)))
        result.update({name: self.config[name] for name in ("model", "provider", "reasoningEffort") if name in self.config})
        if self.context_window is not None:
            result["contextWindow"] = self.context_window
        if self.output_limit is not None:
            result["maxOutputTokens"] = self.output_limit
        if self.requests:
            result["last"] = {key: self.requests[-1][key] for key in ("seq", "total", "prompt") if key in self.requests[-1]}
        return result

    def surface(self, limit=LIMIT):
        result = dict(nodes=window(self.nodes, limit), archive=window(self.archive, limit),
                      droppedNodes=max(0, len(self.nodes)-limit))
        for name, rows in (("surfaceFloor", self.nodes), ("archiveFloor", self.archive)):
            if len(rows) > limit:
                result[name] = rows[-limit-1]["seq"]
        return result

    def command_stats(self):
        settled = [row for row in self.commands if "end" in row]
        return dict(runs=len(settled), failed=sum(row["err"] for row in settled),
                    bg=sum(bool(row.get("background")) for row in settled),
                    ms=sum(row["end"]-row["start"] for row in settled))
