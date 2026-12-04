"""Wire fields used by the original Context timeline, facts and history clients."""
from collections import Counter
from dsh.core.session.current_surface import deriveEventMessage
from dsh.llm.deepseek_image_pricing_current import deepSeekImageTokens
from dsh.llm.token_meter_current import estimate_message
from dsh.llm.token_estimate import estimate_content, estimate_tools_tokens
from dsh.llm.token_projections_current import usage_of
from .operations import command_record, file_operations, job_event, settle_result
from .pricing import add_usage, cost_read
import json
from datetime import datetime


CATEGORIES = dict(zip(("user/message", "developer/message", "assistant/message", "tool/result"),
                      ("user", "inject", "assistant", "tool")))
COUNT_KEYS = ("system", "tools", "user", "inject", "skill", "assistant", "tool")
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
        self._surface_counts = self._empty_counts()
        self._system_tokens = 0
        self.system_archive = []
        self.event_seqs = []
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
        self._tool_calls, self._ptc_rows, self._ptc_files = {}, {}, {}
        self._ptc_starts, self._transport = {}, set()
        self.timing = dict(wallMs=0, ttftMs=0, genMs=0, calls=0, toolsMs=0, toolCalls=0, tools={})
        self._last_request, self._last_usage = None, None
        self.version = self.header.version
        for index, event in enumerate(observation.events):
            if index % 128 == 0:
                signal.throwIfAborted()
            self.fold(event, event["seq"] >= observation.inheritedEventCount)

    @staticmethod
    def _empty_counts():
        return dict(dict.fromkeys(COUNT_KEYS, 0), assistantReasoning=0,
                    assistantAnswerTokens=0, assistantCallTokens=0)

    @staticmethod
    def _adjust_counts(totals, node, direction):
        totals[node["cat"]] += direction * node["tokens"]
        if node["cat"] == "assistant":
            totals["assistantReasoning"] += direction * node.get("reasoning", 0)
            totals["assistantAnswerTokens"] += direction * node.get("answerTokens", 0)
            totals["assistantCallTokens"] += direction * node.get("callTokens", 0)

    def current(self, nodes=None, system=None, header=None):
        if nodes is None:
            totals = self._surface_counts.copy()
        else:
            totals = self._empty_counts()
            for node in nodes:
                self._adjust_counts(totals, node, 1)

        if header is None and self.headers:
            header = self.headers[-1]
        totals["system"] = system["tokens"] if system is not None else self._system_tokens
        totals["tools"] = header.get("toolsTokens", 0) if header else 0
        totals["total"] = sum(totals[key] for key in COUNT_KEYS)
        return totals

    def message(self, event, own):
        kind, data, seq, when = event["type"], event["data"], event["seq"], event["time"]
        message = deriveEventMessage(event, format_version=self.version)
        if message is None:
            return
        text, tokens = text_of(message), estimate_message(message)
        operation = event["surfaceOp"]
        if operation != "append":
            start, end = operation["startSeq"], operation["endSeq"]
            retained = []
            for item in self.systems:
                if start <= item["seq"] <= end:
                    self.system_archive.append(dict(item, gone=seq))
                    self._system_tokens -= item["tokens"]
                else:
                    retained.append(item)
            self.systems = retained
        if kind == "system/message":
            self.systems.append(dict(seq=seq, tokens=tokens, text=text[:12000]))
            self._system_tokens += tokens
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
            identity = (message.get("source") or {}).get("callId", data.get("callId"))
            call = self._tool_calls.pop(identity, None)
            if call:
                name, args, started = call
                node["tool"] = name
                self.files.extend(file_operations(name, args, event, node["err"], data.get("meta")))
                if identity not in self._transport:
                    self.tool_time(name, started, when)
                self._transport.discard(identity)
            command = self._command_calls.get(identity)
            if command:
                meta = data.get("meta")
                if isinstance(meta, dict) and isinstance(meta.get("cwd"), str) and meta["cwd"]:
                    command["cwd"] = meta["cwd"]
                settle_result(command, event, message["content"], node["err"])
            program = call[1].get("description") if call else None
            for op in self._ptc_files.pop(identity, []):
                op["parent"] = seq
                if isinstance(program, str) and program:
                    op["program"] = program
                self.files.append(op)
            for command in self._ptc_rows.pop(identity, []):
                command["parent"] = seq
                self.commands.append(command)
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
        self._adjust_counts(self._surface_counts, node, 1)
        if operation != "append":
            start, end = operation["startSeq"], operation["endSeq"]
            selected = [index for index, item in enumerate(self.nodes) if start <= item["seq"] <= end]
            if selected:
                first, last = selected[0], selected[-1] + 1
                for item in self.nodes[first:last]:
                    self._adjust_counts(self._surface_counts, item, -1)
                    self.archive.append(dict(item, gone=seq))
                self.nodes[first:last] = [node]
                return
        self.nodes.append(node)

    def day(self, when):
        return self.activity.setdefault(day_key(when), dict(usage=Counter(), cost={}, turns=0,
            requests=0, toolCalls=0, toolsMs=0, wallMs=0, skills=Counter(), tools=Counter(), cmds=Counter()))

    def fold(self, event, own):
        kind, data, seq, when = event["type"], event["data"], event["seq"], event["time"]
        self.updated = max(self.updated, when)
        if kind == "request/header":
            header = data["header"]
            self.config = header["config"]
            self.tools_tokens = estimate_tools_tokens(header)
            self.headers.append(dict(header_record(event), toolsTokens=self.tools_tokens,
                                     systemTokens=self._system_tokens))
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
            if started is not None:
                elapsed = max(0, when-started)
                self.timing["wallMs"] += elapsed
                self.day(started)["wallMs"] += elapsed
            if started is not None and self.requests:
                last = self.requests[-1]
                if (last.get("turn"), last.get("step")) == key:
                    last["activeMs"] = max(0, when-started)
        elif kind in ("tool/call", "tool/ptc-dispatch-start"):
            self.tool_call(event, kind == "tool/ptc-dispatch-start")
        elif kind == "tool/ptc-dispatch":
            name, identity = data.get("name"), data.get("subCallId")
            if isinstance(name, str):
                error = data.get("isError") is True
                args = args_of(data)
                self.tally(name, args, when, not error)
                started = self._ptc_starts.pop(identity, None)
                if started is not None:
                    self.tool_time(name, started, when)
                root = data.get("rootCallId")
                rows = file_operations(name, args, event, error)
                if rows and isinstance(root, str):
                    self._ptc_files.setdefault(root, []).extend(rows)
                command = self._command_calls.get(identity)
                if command:
                    settle_result(command, event, data.get("content", []), error, ptc=True)
        elif kind in ("job/registered", "job/settled"):
            tool_call = data.get("toolCall")
            command = self._command_calls.get(tool_call.get("callId")) if isinstance(tool_call, dict) else None
            if command:
                job_event(command, kind, data)
        if kind in MILESTONES:
            row = dict(seq=seq, time=when, kind=MILESTONES[kind])
            for source, target in (("name", "name"), ("shadowedTokenCount", "tokens"),
                                   ("turn", "turn"), ("step", "step")):
                if source in data:
                    row[target] = data[source]
            self.events.append(row)
            self.event_seqs.append(seq)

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
            source = (data.get("message") or {}).get("source") or {}
            provider = self.config.get("provider") or source.get("provider")
            model = self.config.get("model") or source.get("model")
            if self._last_usage and self._last_usage[0] == key:
                _, previous, old_day, old_provider, old_model, old_start, old_end = self._last_usage
                old_day["usage"].subtract(previous)
                old_day["requests"] -= 1
                add_usage(old_day["cost"], old_provider, old_model, old_start, previous, -1)
                add_usage(self.cost, old_provider, old_model, old_end, previous, -1)
                if self.requests:
                    self.requests.pop()
            daily["requests"] += 1
            daily["usage"].update(buckets)
            if usage is not None:
                add_usage(daily["cost"], provider, model, started, buckets)
                add_usage(self.cost, provider, model, when, buckets)
                self._last_usage = key, buckets, daily, provider, model, started, when
            else:
                self._last_usage = None
        current = self._last_request or self.current()
        row = {name: current[name] for name in COUNT_KEYS}
        prompt = buckets["input"] + buckets["cacheRead"] + buckets["cacheWrite"]
        row.update(seq=seq, time=when, total=current["total"], activeMs=max(0, when-started))
        if usage is not None:
            row.update(prompt=prompt, cacheRead=buckets["cacheRead"], output=buckets["output"])
        row.update({name: data[name] for name in ("turn", "step") if name in data})
        self.requests.append(row)
        if own:
            self.timing["calls"] += 1
            first_token = next((chunk["time"] for chunk in data.get("stream", [])
                                if chunk.get("type") == "chunk" and chunk.get("chunk", {}).get("type") in
                                ("text-delta", "reasoning-delta", "tool-arguments-delta")), None)
            if first_token is not None:
                self.timing["ttftMs"] += max(0, first_token-started)
                generation = max(0, when-first_token)
                self.timing["genMs"] += generation
                if usage is not None:
                    output = buckets["output"]
                    self.timing["speedMs"] = self.timing.get("speedMs", 0) + generation
                    self.timing["speedTokens"] = self.timing.get("speedTokens", 0) + output
                    if generation and 0 < output * 1000 / generation <= 1000:
                        row["tps"] = output * 1000 / generation
                self.spans.append(dict(start=started, end=first_token, kind="ttft"))

    def tally(self, name, args, when, success=True):
        value = self.day(when)
        self.tools[name] += 1
        value["tools"][name] += 1
        value["toolCalls"] += 1
        if success and name == "skill" and isinstance(args.get("name"), str):
            skill = args["name"]
            self.skills[skill] += 1
            value["skills"][skill] += 1
    def tool_call(self, event, code_mode):
        data, when = event["data"], event["time"]
        name = data.get("name")
        if not isinstance(name, str):
            return
        args = args_of(data)
        identity = data.get("subCallId" if code_mode else "callId")
        if not code_mode:
            self.tally(name, args, when)
            if isinstance(identity, str):
                self._tool_calls[identity] = name, args, when
        elif isinstance(identity, str):
            self._ptc_starts[identity] = when
            parent = data.get("parentCallId", data.get("rootCallId"))
            if isinstance(parent, str) and parent in self._tool_calls:
                self._transport.add(parent)
        command = command_record(name, args, event, code_mode)
        if command is None or not isinstance(identity, str):
            return
        self._command_calls[identity] = command
        cmd = command["cmd"].strip()
        program = cmd.split(None, 1)[0][:80] if cmd else name
        self.programs[program] += 1
        self.day(when)["cmds"][program] += 1
        if code_mode and isinstance(data.get("rootCallId"), str):
            self._ptc_rows.setdefault(data["rootCallId"], []).append(command)
        else:
            self.commands.append(command)

    def tool_time(self, name, started, when):
        duration = max(0, when-started)
        self.timing["toolsMs"] += duration
        self.timing["toolCalls"] += 1
        stats = self.timing["tools"].setdefault(name, dict(calls=0, ms=0))
        stats["calls"] += 1
        stats["ms"] += duration
        day = self.day(when)
        day["toolsMs"] = day.get("toolsMs", 0) + duration

    def head(self, book=None):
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
        if self.cost:
            result["cost"] = self.cost
            result["costRead"] = cost_read(book, self.cost)
        if self.timing["calls"] or self.timing["toolCalls"]:
            result["timing"] = self.timing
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
        return dict(runs=len(settled), failed=sum(row["status"] in ("failed", "killed") for row in settled),
                    bg=sum(bool(row.get("background")) for row in self.commands),
                    ms=sum(max(0, row["end"]-row["start"]) for row in settled))
