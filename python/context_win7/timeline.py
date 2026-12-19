"""Wire fields used by the original Context timeline, facts and history clients."""
import asyncio
from collections import Counter
from copy import deepcopy
from datetime import datetime
import json
import math
import re

from dsh.cordis.json_text import stringify_json
from dsh.core.session.current_surface import deriveEventMessage
from dsh.llm.deepseek_image_pricing_current import deepSeekImageTokens
from dsh.llm.token_meter_current import estimate_message
from dsh.llm.token_estimate import estimate_content, estimate_structural_block, estimate_tools_tokens
from dsh.llm.token_projections_current import usage_of
from .metering import Step, billed_parts, empty_timing
from .operations import command_record, file_operations, job_event, settle_result
from .pricing import add_usage, cost_read


CATEGORIES = dict(zip(("user/message", "developer/message", "assistant/message", "tool/result"),
                      ("user", "inject", "assistant", "tool")))
COUNT_KEYS = ("system", "tools", "user", "inject", "skill", "assistant", "tool")
LIMIT = 1000
DEFAULT_BOUNDS = dict(maxRequestSteps=1500, maxKeptTurns=300, maxEvents=400, maxNodes=2000,
                      maxArchiveNodes=400, maxFileOps=400, maxCommands=400, maxSpans=2000,
                      maxCommandChars=4096)
SKILL = re.compile(r'<skill_content\s+name="([^"]+)"')


def day_key(stamp):
    return datetime.fromtimestamp(stamp / 1000).date().isoformat()


def text_of(message):
    return "\n".join(block["text"] for block in message.get("content", [])
                     if block.get("type") == "text")


def first_text(message):
    for block in message.get("content", []):
        text = block.get("text") if block.get("type") == "text" else None
        if isinstance(text, str) and text.strip():
            return " ".join(text.split(None, 80)[:80])[:80]
    return ""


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
    definitions = event["data"]["header"].get("tools") or []
    tools = []
    for tool in definitions:
        if not isinstance(tool, dict):
            continue
        row = dict(name=tool.get("name", "?"), tokens=estimate_structural_block(tool))
        if isinstance(tool.get("plugin"), str) and tool["plugin"]:
            row["plugin"] = tool["plugin"]
        tools.append(row)
    return dict(seq=event["seq"], time=event["time"], tools=tools)


def system_record(event, message, position):
    blocks = [block["text"].strip() if block.get("type") == "text" else stringify_json(block)
              for block in message.get("content", [])]
    length = len("\n\n".join(filter(None, blocks)).encode("utf-16-le", "surrogatepass")) // 2
    result = dict(seq=event["seq"], time=event["time"], position=position,
                  tokens=(length + 3)//4 + 4 if length else 0)
    source = message.get("source") or {}
    for field in ("reset", "complete"):
        if source.get(field) is True:
            result[field] = True
    if result.get("reset") and isinstance(event.get("surfaceOp"), dict):
        result["rebuilt"] = True
    def index(value):
        return type(value) in (int, float) and 0 <= value <= 9007199254740991 and value == int(value)
    if isinstance(source.get("sections"), list):
        sections = []
        for item in source["sections"]:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]:
                continue
            state, order = item.get("state"), item.get("order")
            if state not in ("active", "retired"):
                continue
            section = dict(name=item["name"], state=state)
            if state == "active" or "order" in item:
                if type(order) not in (int, float) or not math.isfinite(order):
                    continue
                section["order"] = order
            if index(item.get("contentIndex")):
                section["contentIndex"] = item["contentIndex"]
            if isinstance(item.get("noticeIndex"), list):
                section["noticeIndex"] = [n for n in item["noticeIndex"] if index(n)]
            sections.append(section)
        result["sections"] = sections
    return result


def window(items, size):
    return items[-size:]


class Timeline:
    def __init__(self, observation, signal, bounds=None, *, defer=False):
        self.header = observation.header
        self.bounds = bounds or DEFAULT_BOUNDS
        self.live = observation.source == "live"
        # The session cursor advances on every event. The browser uses rev
        # to invalidate cached detail pages only when their contents change.
        self.next_seq = 0
        self.rev = 0
        self.stats = (observation.projections or {}).get("values", {})
        self.nodes, self.archive, self.systems, self.headers = [], [], [], []
        self.messages = []  # Append order stays stable across surface replacements.
        self.system_archive = []
        self._shadow = None
        self._surface_counts = self._empty_counts()
        self._images = self._surface_tools = 0
        self.requests, self.events, self.files, self.commands, self.spans = [], [], [], [], []
        self._event_counts = Counter()
        self.activity, self.turns = {}, set()
        self.tools, self.skills, self.programs = Counter(), Counter(), Counter()
        cwd = getattr(self.header, "cwd", "") or ""
        self.title = cwd.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or self.header.id
        self.blank = True
        self.updated = self.header.createdAt
        self.last_user = ""
        self.human_inputs = self.answers = 0
        self.running = False
        self.generated = Counter()
        self._cua_boundary = None
        self._agents, self._todos, self._tasks = {}, {}, {}
        self.config, self.cost = {}, {}
        self._header_model = self._header_provider = None
        self.context_window = self.output_limit = None
        self.tools_tokens = 0
        self._command_calls, self._step = {}, None
        self._command_stats = dict(runs=0, failed=0, ms=0, bg=0)
        self._tool_calls, self._ptc_rows, self._ptc_files = {}, {}, {}
        self._ptc_starts, self._transport = {}, set()
        self.timing = empty_timing()
        self.tool_timing = {}
        self.version = self.header.version
        if not defer:
            self.extend(observation.events, observation.inheritedEventCount, signal)

    @classmethod
    async def prepared(cls, observation, signal, bounds):
        """Yield between cold-history batches while holding a single immutable lease."""
        value = cls(observation, signal, bounds, defer=True)
        events = observation.events
        for start in range(0, len(events), 1000):
            if start:
                await asyncio.sleep(0)
            value.extend(events[start:start+1000], observation.inheritedEventCount, signal)
        return value

    def extend(self, events, inherited, signal):
        for index, event in enumerate(events):
            if signal is not None and index % 128 == 0:
                signal.throwIfAborted()
            self.fold(event, event["seq"] >= inherited)

    def request_start(self, size):
        start = max(0, len(self.requests) - min(size, self.bounds["maxRequestSteps"]))
        previous, turns = None, 0
        for index in range(len(self.requests)-1, start-1, -1):
            turn = self.requests[index].get("turn")
            if turn != previous:
                turns += 1
                if turns > self.bounds["maxKeptTurns"]:
                    return index+1
                previous = turn
        return start

    @property
    def turn_count(self):
        return len(self.turns)

    @property
    def step_count(self):
        return len(self.requests)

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

    def current(self, nodes=None):
        if nodes is None:
            totals = self._surface_counts.copy()
        else:
            totals = self._empty_counts()
            for node in nodes:
                self._adjust_counts(totals, node, 1)
        totals["system"] = self._surface_counts["system"]
        totals["tools"] = self.tools_tokens
        totals["total"] = sum(totals[key] for key in COUNT_KEYS)
        return totals

    def _change(self, node, sign):
        self._adjust_counts(self._surface_counts, node, sign)
        self._images += sign * node.get("imgs", 0)
        if node["cat"] == "tool" or (node["cat"] == "skill" and "tool" in node):
            self._surface_tools += sign

    def _replace(self, event, node):
        """Use the surface order for replacements. Sequence numbers can be out of order after compaction."""
        seq, op = event["seq"], event["surfaceOp"]
        shadow, self._shadow = self._shadow, None
        insert = len(self.nodes)
        position = seq
        if isinstance(op, dict):
            start, end = op["startSeq"], op["endSeq"]
            claimed = shadow[0] if shadow and shadow[0] else None
            if claimed is None:
                positions = {row["seq"]: index for index, row in enumerate(self.nodes)}
                if start in positions and end in positions:
                    claimed = {row["seq"] for row in self.nodes[positions[start]:positions[end]+1]}
                else:
                    claimed = {row["seq"] for row in self.nodes + self.systems if start <= row["seq"] <= end}
            kept, dropped = [], 0
            for item in self.systems:
                if item["seq"] in claimed:
                    if item["seq"] == start:
                        position = item["position"]
                    self.system_archive.append(dict(item, gone=seq))
                    self._surface_counts["system"] -= item["tokens"]
                    dropped += item["tokens"]
                else:
                    kept.append(item)
            self.systems = kept
            self.system_archive.sort(key=lambda item: (item["position"], item["seq"]))
            kept = []
            for item in self.nodes:
                if item["seq"] in claimed:
                    insert = min(insert, len(kept))
                    self._change(item, -1)
                    self.archive.append(dict(item, gone=seq))
                    dropped += item["tokens"]
                else:
                    kept.append(item)
            self.nodes = kept
            if shadow:
                shadow[1]["tokens"] = max(0, dropped - node["tokens"])
                if shadow[1]["kind"] == "compaction":
                    shadow[1]["grossTokens"] = dropped
        if event["type"] == "system/message":
            node["position"] = position
            self.systems.append(node)
            self.systems.sort(key=lambda item: (item["position"], item["seq"]))
            self._surface_counts["system"] += node["tokens"]
        else:
            self._change(node, 1)
            self.nodes.insert(insert, node)
            self.messages.append(node)

    def message(self, event, own):
        kind, data, seq, when = event["type"], event["data"], event["seq"], event["time"]
        message = deriveEventMessage(event, format_version=self.version)
        if kind == "system/message":
            before = len(self.nodes)
            self._replace(event, system_record(event, data["message"], seq))
            if len(self.nodes) != before:
                self.rev += 1
            return
        tokens = estimate_message(message) if message else 0
        message = message or data.get("message") or {}
        source = message.get("source") or {}
        category = CATEGORIES[kind]
        if category == "user":
            if source.get("kind") in ("skill-invocation", "skill-catalog"):
                category = "skill"
            elif source.get("kind") not in (None, "", "user") or isinstance(source.get("form"), str):
                category = "inject"
        node = dict(seq=seq, time=when, cat=category, tokens=tokens)
        preview = first_text(message) if category != "tool" else ""
        if source.get("kind") == "plugin":
            if source.get("form") == "notice" and isinstance(source.get("summary"), str):
                preview = source["summary"]
            elif source.get("form") == "snapshot" and isinstance(source.get("sections"), list):
                preview = ", ".join(item["name"] for item in source["sections"]
                                    if isinstance(item, dict) and item.get("name"))[:80]
        if preview and source.get("kind") != "skill-invocation":
            node["text"] = preview
        if isinstance(source.get("form"), str):
            node["form"] = source["form"]
        if category in ("skill", "inject"):
            self.injection(event, node, source, text_of(message), own)
        if category == "assistant":
            blocks = message.get("content", [])
            for key, block_type in (("reasoning", "reasoning"), ("answerTokens", "text"), ("callTokens", "tool-call")):
                amount = estimate_content([b for b in blocks if b["type"] == block_type])
                if amount:
                    node[key] = amount
            if not preview:
                calls = [b["name"] for b in blocks if b["type"] == "tool-call"][:3]
                if calls:
                    node["calls"] = calls
            elif own:
                self.answers += 1
        if category == "user" and own:
            if preview:
                self.last_user = preview
            self.human_inputs += 1
        if category == "tool":
            failed = message.get("isError") is True
            if failed:
                node["err"] = True
            identity = (message.get("source") or {}).get("callId", data.get("callId"))
            call = self._tool_calls.pop(identity, None)
            if call:
                name, args, started = call
                node["tool"] = name
                self.files.extend(file_operations(name, args, event, failed, data.get("meta")))
                if identity not in self._transport:
                    self.tool_time(name, started, when)
                if self._step:
                    self._step.spans.append((started, when, "tools"))
                    if name == "ask_user_question":
                        self._step.waits.append((started, when))
                if name == "ask_user_question":
                    self.human_inputs += 1
                self._transport.discard(identity)
            if node.get("tool") in (None, "skill") and not failed:
                found = SKILL.search(text_of(message))
                skill = found[1] if found else call[1].get("name") if call else None
                if isinstance(skill, str) and skill:
                    node.update(cat="skill", skill=skill, tool="skill")
                    if own:
                        self.note_skill(skill, when)
                        self.mark(event, "inject", form="instructions", sub="skill", name=skill, tokens=tokens)
            if own and node.get("tool"):
                self.tally(node["tool"], when)
            command = self._command_calls.get(identity)
            if command:
                meta = data.get("meta")
                if isinstance(meta, dict) and isinstance(meta.get("cwd"), str) and meta["cwd"]:
                    command["cwd"] = meta["cwd"]
                self.settle(command, event, message["content"], failed)
            program = call[1].get("description") if call else None
            for op in self._ptc_files.pop(identity, []):
                op["parent"] = seq
                if isinstance(program, str) and program:
                    op["program"] = program
                self.files.append(op)
            for command in self._ptc_rows.pop(identity, []):
                command["parent"] = seq
                self.commands.append(command)
                self.tally_settled(command)
        images = sum(block["type"] == "image" for block in message.get("content", []))
        for block in message.get("content", []):
            ref = block.get("attachment", {})
            width, height = ref.get("width"), ref.get("height")
            # Restored JSONL uses JS numbers (e.g. 640.0), live attachments use ints.
            if block["type"] == "image" and all(type(n) in (int, float) and 0 < n <= 2**31-1 and int(n) == n
                                                for n in (width, height)):
                try:
                    node["tokens"] += deepSeekImageTokens(int(width), int(height)) + 4 - estimate_content([block])
                except ValueError:
                    pass
        if images:
            node["imgs"] = images
        self._replace(event, node)
        return node

    def day(self, when):
        key = day_key(when)
        if key not in self.activity:
            self.activity[key] = dict(usage=Counter(), cost={}, turns=0, requests=0, timing=Counter(),
                                      parts=Counter(), last={}, skills=Counter(), tools=Counter(), cmds=Counter())
        return self.activity[key]

    def mark(self, event, kind, **fields):
        row = dict(seq=event["seq"], time=event["time"], kind=kind, **fields)
        # Inject markers share their message revision. A workflow event can
        # generate several markers in one revision (e.g. add and finish).
        if kind != "inject" and (not self.events or self.events[-1]["seq"] != event["seq"]):
            self.rev += 1
        self.events.append(row)
        self._event_counts[kind] += 1
        return row

    def note_skill(self, skill, when):
        self.skills[skill] += 1
        day = self.day(when)
        day["skills"][skill] += 1
        day["last"]["skills", skill] = when

    def injection(self, event, node, source, text, own):
        kind = source.get("kind")
        fields = dict(form=source.get("form") or "context", tokens=node["tokens"])
        if kind == "skill-invocation":
            name = source.get("name") or "?"
            fields.update(sub="skill", name=name)
            node["skill"] = name
            if own:
                self.note_skill(name, event["time"])
        else:
            name = source.get("plugin") or kind
            if kind == "agent-instructions" and isinstance(source.get("changes"), list):
                paths = [c["path"] for c in source["changes"] if isinstance(c, dict) and c.get("path")]
                name = ", ".join(dict.fromkeys(paths)) or name
            if name:
                node["name"] = fields["name"] = name
            if fields["form"] == "notice" and source.get("summary"):
                fields["detail"] = source["summary"]
        agent = None
        if kind in ("agent-message", "subagent-settled", "team-message"):
            sender = source.get("senderSessionId") or source.get("senderId")
            alias = self._agents.get(sender, {})
            match = re.match(r"^(?:Agent (\S+) sent a message:|Background subagent (\S+))", text)
            token = (match[1] or match[2]) if match else None
            agent = (token if token != sender else None) or alias.get("name") or source.get("senderName")
            agent = agent or alias.get("member") or alias.get("label")
        elif kind == "session-reference":
            labels = [ref.get("label") for ref in source.get("references", []) if isinstance(ref, dict)
                      and ref.get("label") and ref.get("label") != ref.get("sessionId")]
            if labels:
                agent = labels[0] + (" +{}".format(len(labels)-1) if len(labels) > 1 else "")
        if isinstance(agent, str) and agent:
            node["agent"] = fields["agent"] = agent[:120]
        if own:
            self.mark(event, "inject", **fields)

    def fold(self, event, own):
        kind, data, seq, when = event["type"], event.get("data") or {}, event["seq"], event["time"]
        self.next_seq = int(seq) + 1
        # Match sessionListMetadata. A newly opened workspace already has
        # permission events, and background events do not move a chat up.
        if kind == "turn/start":
            self.blank = False
        elif kind == "user/message" and (data.get("source") or {}).get("kind") == "user":
            self.updated = max(self.header.createdAt, when)
        if self._step and kind not in ("subagent/catalog", "team/member"):
            self._step.observe(event)
        if kind == "request/header":
            header = data["header"]
            previous = self._header_model
            config = header.get("config") or {}
            self.config = {key: config.get(key, self.config.get(key)) for key in ("provider", "model")
                           if isinstance(config.get(key, self.config.get(key)), str)}
            if config.get("reasoningEffort"):
                self.config["reasoningEffort"] = config["reasoningEffort"]
            model = self.config.get("model")
            if isinstance(config.get("model"), str):
                self._header_model = config["model"]
            if isinstance(config.get("provider"), str):
                self._header_provider = config["provider"]
            if own and previous and model and previous != model and data.get("reason") in ("change", "resume"):
                self.mark(event, "model", **{"from": previous, "to": model})
            self.tools_tokens = estimate_tools_tokens(header)
            self.headers.append(header_record(event))
            limit = config.get("maxTokens")
            self.output_limit = limit if type(limit) in (float, int) and limit > 0 else None
        elif kind == "request/context":
            self.config = dict(self.config, **{name: data[name] for name in ("provider", "model") if name in data})
            self.context_window = data.get("contextWindow", self.context_window)
            self.output_limit = data.get("maxOutputTokens", self.output_limit)
        if kind == "assistant/message":
            self.rev += 1
            self.request(event, own)
        elif (kind == "system/message" or kind in CATEGORIES) and "surfaceOp" in event:
            if kind != "system/message":
                self.rev += 1
            self.message(event, own)
        if not own:
            return
        if kind == "session/title" and data.get("title"):
            self.title = data["title"]
        elif kind == "turn/start":
            self.running = self.live
        elif kind == "turn/end":
            self.running = False
        elif kind == "step/start":
            self._step = Step(when)
        elif kind == "step/end" and self._step:
            self.rev += 1
            figures, spans, active = self._step.finish(when)
            self.spans.extend(spans)
            self.add_timing(self._step.start, figures)
            if self._step.response is not None:
                self.requests[-1]["activeMs"] = active
            self._step = None
        elif kind in ("tool/call", "tool/ptc-dispatch-start"):
            self.tool_call(event, kind == "tool/ptc-dispatch-start")
        elif kind == "tool/ptc-dispatch":
            name, identity = data.get("name"), data.get("subCallId")
            if isinstance(name, str):
                error = data.get("isError") is True
                args = args_of(data)
                self.tally(name, when)
                self.tool_mark(event, name, args)
                if name == "skill" and not error:
                    found = SKILL.search(text_of(data))
                    skill = args.get("name") or (found[1] if found else None)
                    if isinstance(skill, str) and skill:
                        self.note_skill(skill, when)
                started = self._ptc_starts.pop(identity, None)
                if started is not None:
                    self.tool_time(name, started, when)
                root = data.get("rootCallId")
                rows = file_operations(name, args, event, error)
                if rows and isinstance(root, str):
                    self._ptc_files.setdefault(root, []).extend(rows)
                command = self._command_calls.get(identity)
                if command:
                    self.settle(command, event, data.get("content", []), error, ptc=True)
        elif kind in ("job/registered", "job/settled"):
            tool_call = data.get("toolCall")
            command = self._command_calls.get(tool_call.get("callId")) if isinstance(tool_call, dict) else None
            if command:
                before = dict(command)
                job_event(command, kind, data)
                if command != before and (not command.get("codeMode") or "parent" in command):
                    self.rev += 1
                    if before["status"] == "running":
                        self.tally_settled(command)
        elif kind in ("compaction/summary", "compaction/prune"):
            summary = kind == "compaction/summary"
            row = self.mark(event, "compaction" if summary else "prune", tokens=data.get("shadowedTokenCount", 0))
            if isinstance(data.get("shadowedSeqs"), list):
                self._shadow = set(data["shadowedSeqs"]), row
                if summary:
                    row["count"] = len(data["shadowedSeqs"])
        elif kind == "plan/mode" and isinstance(data.get("active"), bool):
            self.mark(event, "mode", name="plan.on" if data["active"] else "plan.off")
        elif kind in ("goal/change", "team/task", "todo/write", "subagent/catalog", "team/member"):
            self.workflow(event)

    def add_timing(self, stamp, figures):
        self.timing.update(figures)
        self.day(stamp)["timing"].update(figures)

    def request(self, event, own):
        # The payload is the complete surface immediately before the assistant
        # message. Headers and injected messages can arrive after step/start.
        data, seq, when = event["data"], event["seq"], event["time"]
        started = self._step.start if self._step else when
        current = self.current()
        usage = usage_of(event) if "usage" in data or "stream" in data else None
        row = {name: current[name] for name in COUNT_KEYS}
        row.update(seq=seq, time=when, total=current["total"])
        if usage is not None:
            buckets = usage_fields(usage)
            row.update(prompt=buckets["input"] + buckets["cacheRead"] + buckets["cacheWrite"],
                       cacheRead=buckets["cacheRead"], output=buckets["output"])
        row.update({name: data[name] for name in ("turn", "step") if name in data})
        self.requests.append(row)
        node = self.message(event, own) if "surfaceOp" in event else {}
        if not own:
            return
        daily = self.day(started)
        if "turn" in data and data["turn"] not in self.turns:
            self.turns.add(data["turn"])
            daily["turns"] += 1
        daily["requests"] += 1
        figures = self._step.decode(data.get("stream", []), row) if self._step else Counter()
        figures["calls"] = 1
        self.add_timing(started, figures)
        generated = Counter(reasoning=node.get("reasoning", 0), answers=node.get("answerTokens", 0),
                            calls=node.get("callTokens", 0))
        if usage is not None:
            if type(usage.get("reasoningTokens")) in (int, float):
                generated["reasoning"] = min(usage["reasoningTokens"], buckets["output"])
            daily["usage"].update(buckets)
            daily["parts"].update(billed_parts(current, buckets, generated))
            provider = self.config.get("provider")
            model = self.config.get("model")
            # Activity uses the model chosen at the request header. A context
            # event can refine just the timeline's provider/model afterwards.
            add_usage(daily["cost"], self._header_provider, self._header_model, started, buckets)
            add_usage(self.cost, provider, model, when, buckets)
        self.generated.update(generated)

    def tally(self, name, when):
        if not name or name == "__proto__":
            return
        name = name[:120]
        value = self.day(when)
        if name in self.tools or len(self.tools) < 128:
            self.tools[name] += 1
        value["tools"][name] += 1
        value["last"]["tools", name] = when

    def tool_mark(self, event, name, args):
        if name in ("cua", "cua_run_code"):
            boundary = self.requests[-1]["seq"] if self.requests else -1
            if boundary != self._cua_boundary:
                self._cua_boundary = boundary
                self.mark(event, "cua")
        if name == "ask_user_question" and isinstance(args.get("questions"), list):
            items = [q["question"][:120] for q in args["questions"] if isinstance(q, dict)
                     and isinstance(q.get("question"), str) and q["question"].strip()]
            if items:
                self.mark(event, "ask", name=items[0], count=len(items), items=items[:8])

    def workflow(self, event):
        kind, data = event["type"], event["data"]
        if kind == "goal/change":
            op, goal = data.get("operation"), data.get("goal")
            name = goal.get("objective") if isinstance(goal, dict) else None
            if op in ("create", "complete") and isinstance(name, str) and name.strip():
                self.mark(event, "goal-"+op, name=name.strip()[:120], count=1)
        elif kind == "todo/write" and isinstance(data.get("todos"), list):
            current = {t["content"]: t.get("status") for t in data["todos"] if isinstance(t, dict)
                       and isinstance(t.get("content"), str) and t["content"].strip()}
            added = current.keys() - self._todos.keys()
            done = [name[:120] for name, status in current.items() if status == "completed"
                    and name in self._todos and self._todos[name] != status]
            if added:
                self.mark(event, "todo-add", count=len(added))
            if done:
                self.mark(event, "todo-done", count=len(done), items=done[:8], name=done[0])
            self._todos = current
        elif kind == "team/task" and isinstance(data.get("task"), dict):
            task = data["task"]
            identity, status, name = task.get("id"), task.get("status"), task.get("subject")
            if not isinstance(identity, str) or not isinstance(name, str) or not name:
                return
            if status == "deleted":
                self._tasks.pop(identity, None)
            elif status in ("pending", "in_progress", "completed"):
                if identity not in self._tasks:
                    self.mark(event, "team-task-create", count=1)
                elif status == "completed" and self._tasks[identity] != status:
                    self.mark(event, "team-task-complete", count=1, name=name[:120])
                self._tasks[identity] = status
        elif kind in ("subagent/catalog", "team/member"):
            member = data.get("member") if kind == "team/member" else data
            if not isinstance(member, dict):
                return
            identity = member.get("childId" if kind == "subagent/catalog" else "id")
            if not isinstance(identity, str) or not identity:
                return
            alias = self._agents.setdefault(identity, {})
            if len(self._agents) > 512:
                del self._agents[next(iter(self._agents))]
            for key in ("name", "label"):
                if isinstance(member.get(key), str) and member[key].strip():
                    alias["member" if kind == "team/member" else key] = member[key].strip()[:120]
            if kind == "subagent/catalog":
                name = alias.get("name") or alias.get("label")
                if name:
                    spawn = self.mark(event, "agent", name=name, form="spawn")
                    if alias.get("label") and alias["label"] != name:
                        spawn["detail"] = alias["label"]
                    if data.get("mode") in ("one-shot", "continuable", "external", "unknown"):
                        spawn["sub"] = data["mode"]

    def tool_call(self, event, code_mode):
        data, when = event["data"], event["time"]
        name = data.get("name")
        if not isinstance(name, str):
            return
        args = args_of(data)
        identity = data.get("subCallId" if code_mode else "callId")
        if not code_mode:
            self.tool_mark(event, name, args)
            if isinstance(identity, str):
                self._tool_calls[identity] = name, args, when
        elif isinstance(identity, str):
            self._ptc_starts[identity] = when
            parent = data.get("parentCallId")
            if isinstance(parent, str) and parent in self._tool_calls:
                self._transport.add(parent)
        command = command_record(name, args, event, code_mode, self.bounds["maxCommandChars"])
        if command is None or not isinstance(identity, str):
            return
        self._command_calls[identity] = command
        cmd = command["cmd"].strip()
        program = cmd.split(None, 1)[0][:120] if cmd and name != "run_code" else name
        if program != "__proto__" and (program in self.programs or len(self.programs) < 128):
            self.programs[program] += 1
        if command.get("background"):
            self._command_stats["bg"] += 1
        self.day(when)["cmds"][program] += 1
        self.day(when)["last"]["cmds", program] = when
        if code_mode and isinstance(data.get("rootCallId"), str):
            self._ptc_rows.setdefault(data["rootCallId"], []).append(command)
        else:
            self.commands.append(command)
            self.rev += 1

    def tool_time(self, name, started, when):
        duration = max(0, when-started)
        self.add_timing(self._step.start if self._step else started, dict(toolsMs=duration, toolCalls=1))
        stats = self.tool_timing.setdefault(name, dict(calls=0, ms=0))
        stats["calls"] += 1
        stats["ms"] += duration

    def head(self, book=None):
        event_counts = self._event_counts
        result = dict(ok=True, current=self.current(), detailRev=self.rev, requests=[], events=[],
                      nodes=[], archive=[], droppedNodes=0, toolCalls=self._surface_tools,
                      humanInputs=self.human_inputs, answers=self.answers,
                      images=self._images,
                      counts=dict(turns=self.turn_count, steps=self.step_count, events=len(self.events),
                                  injects=event_counts["inject"], compactions=event_counts["compaction"],
                                  prunes=event_counts["prune"], modelSwitches=event_counts["model"],
                                  skills=len(self.skills)))
        if self.last_user:
            result["lastUser"] = self.last_user
        if self.tools:
            result["toolTally"] = dict(self.tools)
        if self.programs:
            result["programTally"] = dict(self.programs)
        if self.systems:
            result["systems"] = deepcopy(self.systems)
        if self.skills:
            result["skillNames"] = list(self.skills)
        if self.has_command_stats:
            result["commandStats"] = self.command_stats()
        for category, field in (("reasoning", "generatedReasoning"), ("answers", "generatedAnswerTokens"),
                                ("calls", "generatedCallTokens")):
            if self.generated[category]:
                result[field] = self.generated[category]
        result.update({name: self.config[name] for name in ("model", "provider", "reasoningEffort") if name in self.config})
        if self.context_window is not None:
            result["contextWindow"] = self.context_window
        if self.output_limit is not None:
            result["maxOutputTokens"] = self.output_limit
        if self.requests:
            result["last"] = {key: self.requests[-1][key] for key in ("seq", "total", "prompt") if key in self.requests[-1]}
        if self.cost:
            result["cost"] = deepcopy(self.cost)
            result["costRead"] = cost_read(book, self.cost)
        if any(self.timing.values()):
            result["timing"] = dict(self.timing, tools=deepcopy(self.tool_timing))
        if self.activity:
            keys = sorted(self.activity)[-400:]
            timing = {k: dict(empty_timing(), **self.activity[k]["timing"]) for k in keys
                      if self.activity[k]["timing"]}
            parts = {k: dict(self.activity[k]["parts"]) for k in keys if self.activity[k]["parts"]}
            if timing:
                result["timingDays"] = timing
            if parts:
                result["tokenDays"] = parts
        return result

    def surface(self, limit=None):
        limit = limit or self.bounds["maxNodes"]
        archive_limit = self.bounds["maxArchiveNodes"]
        pinned, dropped, floor = [], 0, 0
        for item in self.nodes[:-limit]:
            if item["cat"] in ("skill", "inject"):
                pinned.append(item)
            else:
                dropped += 1
                floor = max(floor, item["seq"])
        start = max(0, len(self.archive) - archive_limit)
        if self.requests:
            oldest = self.requests[self.request_start(self.bounds["maxRequestSteps"])]["seq"]
            while start < len(self.archive) and self.archive[start]["gone"] <= oldest:
                start += 1
        result = dict(nodes=pinned + window(self.nodes, limit), archive=self.archive[start:], droppedNodes=dropped)
        if dropped:
            result["surfaceFloor"] = floor
        if start:
            result["archiveFloor"] = self.archive[start-1]["gone"]
        return result

    def settle(self, command, event, blocks, failed, ptc=False):
        background, running = command.get("background"), command["status"] == "running"
        settle_result(command, event, blocks, failed, ptc)
        if command.get("background") and not background:
            self._command_stats["bg"] += 1
        if running and not ptc:
            self.tally_settled(command)

    def tally_settled(self, command):
        if command["status"] == "running":
            return
        self._command_stats["runs"] += 1
        self._command_stats["failed"] += int(command["status"] in ("failed", "killed"))
        self._command_stats["ms"] += max(0, command["end"]-command["start"])

    @property
    def has_command_stats(self):
        return bool(self._command_stats["runs"] or self._command_stats["bg"])

    def command_stats(self):
        return dict(self._command_stats)
