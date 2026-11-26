"""Fleet event fold for preview, paged history and full message inspection."""
import json
import re


RELAY = re.compile(r"^(?:Agent \S+ sent a message: |Team message from ([^:\n]{1,64}):\s*)")
MAILBOX = re.compile(r"^Team message \S+ from ([^:]{1,64}):\s*")
REMINDER = re.compile(r"^\s*<system-reminder>[\s\S]*?</system-reminder>\s*")
ROSTER_FIELDS = ("provider", "context")
DESCRIPTOR_FIELDS = ("label", "provider", "agentProvider", "agentModel", "agentReasoningEffort", "persona")


def text_fields(data, keys):
    return {key: data[key] for key in keys if isinstance(data.get(key), str) and data[key]}


def content_text(message, text_only=False):
    return "".join(block["text"] for block in message.get("content", [])
                   if isinstance(block, dict) and isinstance(block.get("text"), str)
                   and (not text_only or block.get("type") == "text"))


def clip(text, limit):
    if limit is None:
        return text, False
    encoded = text.encode("utf-16-le", "surrogatepass")
    if len(encoded) <= limit * 2:
        return text, False
    return encoded[:limit*2].decode("utf-16-le", "surrogatepass") + "…", True


def settlement_fields(row, summary, raw, limit):
    rest = raw[len(summary):].strip()
    report, marker, structured = rest.partition("Structured result: ")
    report = report.strip()
    if report in ("It left no closing message.",
                  "It sent you a message just before finishing, so its closing message is omitted."):
        report = ""
    if report.startswith("Its closing message:"):
        report = report[len("Its closing message:"):].strip()
    structured, diagnostic = structured.strip(), ""
    if marker and structured.startswith(("{", "[")):
        try:
            _, end = json.JSONDecoder().raw_decode(structured)
            structured, diagnostic = structured[:end], structured[end:].strip()
        except ValueError:
            pass
    for name, text in (("summary", summary), ("report", report), ("structured", structured), ("diagnostic", diagnostic)):
        if text:
            row[name], clipped = clip(text, limit)
            if clipped:
                row["clipped"] = True


def communication(event, message, limit):
    source = message.get("source") or {}
    kind = source.get("kind")
    if kind not in ("agent-message", "team-message", "subagent-settled"):
        return None
    raw = content_text(message)
    row = dict(seq=event["seq"], time=event["time"],
               kind={"agent-message":"relay", "team-message":"mailbox", "subagent-settled":"settled"}[kind])
    if kind == "subagent-settled":
        summary = source.get("summary", "").strip()
        raw = raw.strip()
        if summary and not raw.startswith(summary):
            raw = summary
        if summary:
            settlement_fields(row, summary, raw, limit)
    else:
        prefix = (MAILBOX if kind == "team-message" else RELAY).match(raw)
        name = source.get("senderName") or source.get("agentAddress") or (prefix[1] if prefix else None)
        if isinstance(name, str) and name:
            row["fromName"] = name
        if prefix:
            raw = raw[prefix.end():]
    sender = source.get("senderId" if kind == "team-message" else "senderSessionId")
    if isinstance(sender, str) and sender:
        row["from"] = sender
    if not raw.strip():
        return None
    row["text"], clipped = clip(raw, limit)
    if clipped:
        row["clipped"] = True
    return row


def fleet_detail(observation, mode="preview", signal=None):
    messages, delegations, roster = [], {}, {}
    catalog, team = {}, {}
    detail = dict(messages=messages, truncated=False)
    for index, event in enumerate(observation.events):
        if signal is not None and index % 128 == 0:
            signal.throwIfAborted()
        kind, data, seq, when = event["type"], event["data"], event["seq"], event["time"]
        if kind in ("subagent/catalog", "team/member") and seq < observation.inheritedEventCount:
            continue
        if kind == "subagent/catalog":
            child, created, category = data.get("childId"), data.get("childCreatedAt"), data.get("mode")
            if not child or type(created) not in (int, float) or category not in ("one-shot", "continuable", "external", "unknown"):
                continue
            if category == "continuable" and not data.get("label"):
                continue
            fields = text_fields(data, ("label",))
            delegations[child] = dict(seq=seq, time=created, to=child, mode=category, **fields)
            catalog[child] = dict(id=child, createdAt=created, mode=category, **fields, **text_fields(data, ("name",)))
        elif kind == "team/member":
            member = data.get("member")
            if not isinstance(member, dict):
                continue
            name, child = member.get("name"), member.get("id")
            if isinstance(name, str) and name:
                roster[name] = dict(name=name, description=member.get("description") or "", **text_fields(member, ROSTER_FIELDS))
            if isinstance(child, str) and child and child != data.get("teamId"):
                team[child] = dict(id=child, createdAt=when, mode="continuable", **text_fields(member, ("name","description","phase")))
                if member.get("phase") == "active":
                    row = dict(seq=seq, time=when, to=child, mode="continuable")
                    if member.get("description"):
                        row["label"] = member["description"]
                    delegations.setdefault(child, row)
        elif kind == "subagent/descriptor" and data.get("mode") in ("one-shot", "continuable"):
            detail["descriptor"] = dict(mode=data["mode"], **text_fields(data, DESCRIPTOR_FIELDS))
        elif kind == "assistant/message":
            answer = content_text(data["message"], text_only=True)
            if answer.strip():
                shown, clipped = clip(answer, None if mode == "full" else 300)
                detail["lastReply"] = dict(time=when, text=shown)
                detail["truncated"] |= clipped
        elif kind in ("user/message", "developer/message"):
            message = data.get("message", data)
            row = communication(event, message, None if mode == "full" else 400)
            if row:
                messages.append(row)
                detail["truncated"] |= row.get("clipped", False)
            elif kind == "user/message" and "initialPrompt" not in detail and (message.get("source") or {}).get("kind", "user") == "user":
                prompt = REMINDER.sub("", content_text(message), count=1)
                if prompt.strip():
                    detail["initialPrompt"], clipped = clip(prompt, None if mode == "full" else 1600)
                    detail["truncated"] |= clipped
    if mode == "preview" and len(messages) > 80:
        detail.update(messagesTotal=len(messages), truncated=True)
        messages = messages[-80:]
    detail["messages"] = list(reversed(messages))
    if roster:
        detail["roster"] = list(roster.values())
    if delegations:
        detail["delegations"] = sorted(delegations.values(), key=lambda row: row["seq"])
    members = [dict(team.get(child, {}), **catalog.get(child, {})) for child in dict.fromkeys([*catalog, *team])]
    return detail, sorted(members, key=lambda row: (row["createdAt"], row["id"]))
