"""Request-local token allocation and non-overlapping step timing for dsh-context."""
from collections import Counter
import math


TOKEN_KEYS = ("system", "tools", "user", "inject", "skill", "toolCalls",
              "thinking", "answers", "unattributed")
TIMING_KEYS = ("wallMs", "ttftMs", "genMs", "calls", "toolsMs", "toolBusyMs", "toolCalls")


def empty_timing():
    return Counter(dict.fromkeys(TIMING_KEYS, 0))


def share(value, total, target):
    # All token counts are non-negative. Match Math.round, including halves.
    return math.floor(value * target / total + 0.5) if total else 0


def billed_parts(current, usage, generated):
    """Split the actual input and output, balancing rounding against billed tokens."""
    prompt = usage["input"] + usage["cacheRead"] + usage["cacheWrite"]
    output = usage["output"]
    def portion(key):
        return share(current[key], current["total"], prompt)
    parts = Counter({key: portion(key) for key in TOKEN_KEYS[:5]})
    assistant = portion("assistant")
    thinking = min(current["assistant"], current["assistantReasoning"])
    answers = min(current["assistant"] - thinking, current["assistantAnswerTokens"])
    calls = min(current["assistant"] - thinking - answers, current["assistantCallTokens"])
    content = thinking + answers + calls
    non_call = share(thinking + answers, content, assistant)
    parts["thinking"] = share(thinking, content, assistant)
    parts["answers"] = non_call - parts["thinking"]
    parts["toolCalls"] = portion("tool") + assistant - non_call
    reasoning = min(output, generated["reasoning"])
    visible = generated["answers"] + generated["calls"]
    if not visible and reasoning:
        reasoning = output
    answer = share(generated["answers"], visible, output - reasoning)
    parts["thinking"] += reasoning
    parts["answers"] += answer
    parts["toolCalls"] += output - reasoning - answer
    difference = prompt + output - sum(parts.values())
    if difference > 0:
        parts["unattributed"] = difference
    elif difference < 0:
        for key in reversed(TOKEN_KEYS):
            trim = min(parts[key], -difference)
            parts[key] -= trim
            difference += trim
            if not difference:
                break
    return +parts


def stream_timing(stream, end):
    """Recognize both durable delta runs and individual stream chunks."""
    first, blocks = None, []
    for item in stream or ():
        if item.get("type") == "chunk":
            chunk, when = item.get("chunk") or {}, item.get("time")
            if type(when) not in (int, float):
                continue
            kind = chunk.get("type")
            if kind == "block-start":
                blocks.append((when, chunk.get("blockType")))
            elif first is None and (
                    (kind in ("text-delta", "reasoning-delta") and chunk.get("text")) or
                    (kind == "tool-call-delta" and (chunk.get("argumentsDelta") or "name" in chunk))):
                first = when
        elif first is None:
            when = item.get("time0")
            if type(when) not in (int, float):
                continue
            tool = item.get("type") == "tool-call-chunks"
            if tool and "name" in item:
                first = when
                continue
            offsets = item.get("dt") or []
            for i, fragment in enumerate(item.get("args" if tool else "texts") or []):
                if i:
                    if i > len(offsets) or type(offsets[i-1]) not in (int, float):
                        break
                    when += offsets[i-1]
                if fragment:
                    first = when
                    break
    spans = []
    for index, (start, kind) in enumerate(blocks):
        stop = blocks[index+1][0] if index+1 < len(blocks) else end
        if kind in ("text", "reasoning", "tool-call") and stop > start:
            spans.append((start, stop, "toolarg" if kind == "tool-call" else kind))
    return first, spans


def merged(intervals, start, end):
    result = []
    for left, right in sorted(intervals):
        left, right = max(start, left), min(end, right)
        if right <= left:
            continue
        if result and left <= result[-1][1]:
            result[-1] = (result[-1][0], max(right, result[-1][1]))
        else:
            result.append((left, right))
    return result


def paint(rows, kind, start, end, idle):
    """Paint a half-open span once, carving waits out of active time."""
    skipped = 0
    for left, right in idle:
        if left >= end:
            break
        if right <= start:
            continue
        if left > start:
            rows.append(dict(kind=kind, start=start, end=left))
        skipped += min(end, right) - max(start, left)
        start = min(end, right)
    if start < end:
        rows.append(dict(kind=kind, start=start, end=end))
    return skipped


class Step:
    def __init__(self, start):
        self.start = start
        self.first = self.response = None
        self.approvals = {}
        self.waits, self.beats, self.spans = [], [], []

    def observe(self, event):
        when, kind, data = event["time"], event["type"], event.get("data") or {}
        if len(self.beats) <= 1024:
            self.beats.append(when)
        if kind == "approval/asked" and isinstance(data.get("id"), str):
            self.approvals[data["id"]] = when
        elif kind == "approval/decided" and data.get("id") in self.approvals:
            self.waits.append((self.approvals.pop(data["id"]), when))
        elif kind == "assistant/attempt" and self.first is None:
            self.first = stream_timing(data.get("stream", []), when)[0]

    def decode(self, stream, request):
        end = self.response = request["time"]
        first, spans = stream_timing(stream, end)
        first = self.first if self.first is not None else first
        figures = Counter()
        if first is None:
            return figures
        figures["ttftMs"] = max(0, first - self.start)
        duration = figures["genMs"] = max(0, end - first)
        self.spans.append((self.start, first, "ttft"))
        if "output" in request:
            figures["speedMs"] = duration
            figures["speedTokens"] = request["output"]
            tps = 1000 * request["output"] / duration if duration else 0
            if 0 < tps <= 1000:
                request["tps"] = tps
        cursor = None
        for left, right, kind in spans:
            start = first if cursor is None else max(left, cursor)
            stop = min(right, end)
            if stop > start:
                self.spans.append((start, stop, kind))
                label = "toolArg" if kind == "toolarg" else kind
                figures[label+"Ms"] += stop-start
                figures[label+"Blocks"] += 1
                cursor = stop
        return figures

    def finish(self, end):
        self.waits.extend((left, end) for left in self.approvals.values())
        wall = max(0, end - self.start)
        active = wall - sum(b-a for a, b in merged(self.waits, self.start, end))
        zone = self.response if self.response is not None else self.start
        waits = merged(self.waits, zone, end)
        gaps = []
        if len(self.beats) <= 1024:
            prev = zone
            for beat in self.beats + [end]:
                if beat - prev >= 120000:
                    gaps.append((prev, beat))
                prev = max(beat, prev)
        idle = merged(gaps + waits, zone, end)
        rows, cursor, skipped = [], self.start, 0
        for left, right, kind in sorted(self.spans):
            left, right = max(cursor, left), min(end, right)
            if right <= left:
                continue
            skipped += paint(rows, "other", cursor, left, idle)
            skipped += paint(rows, kind, left, right, waits)
            cursor = right
        skipped += paint(rows, "other", cursor, end, idle)
        busy = sum(row["end"] - row["start"] for row in rows if row["kind"] == "tools")
        figures = Counter(wallMs=wall, toolBusyMs=busy)
        if skipped:
            figures["idleMs"] = skipped
        return figures, rows, active
