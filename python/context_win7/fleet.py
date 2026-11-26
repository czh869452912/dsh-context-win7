"""Fleet detail and direct-child catalogue projected from durable events."""
from .timeline import text_of


def fleet_detail(observation, history=False):
    messages, members, delegations = [], {}, []
    initial, last, descriptor = None, None, None
    for event in observation.events[observation.inheritedEventCount:]:
        kind, data, seq, when = event["type"], event["data"], event["seq"], event["time"]
        if kind == "subagent/catalog" and isinstance(data.get("childId"), str):
            child = data["childId"]
            mode = data.get("mode", "unknown")
            label = data.get("label")
            row = dict(id=child, mode=mode)
            if isinstance(data.get("childCreatedAt"), (int, float)):
                row["createdAt"] = data["childCreatedAt"]
            for key in ("label", "name", "description", "phase"):
                if isinstance(data.get(key), str):
                    row[key] = data[key]
            if child not in members:
                item = dict(seq=seq, time=when, to=child, mode=mode)
                if label is not None:
                    item["label"] = label
                delegations.append(item)
            members[child] = row
        elif kind == "subagent/descriptor" and data.get("mode") in ("one-shot", "continuable"):
            descriptor = {key: data[key] for key in ("mode", "label", "provider", "agentModel", "persona") if key in data}
        elif kind == "user/message" and initial is None:
            initial = text_of(data)[:8000]
        elif kind == "assistant/message":
            answer = text_of(data["message"])
            if answer:
                last = dict(time=when, text=answer[:8000])
        if kind == "developer/message":
            source = data["message"].get("source") or data.get("source", {})
            form = source.get("kind")
            if form in ("agent-message", "team-message", "subagent-settled"):
                row = dict(seq=seq, time=when,
                           kind={"agent-message": "relay", "team-message": "mailbox", "subagent-settled": "settled"}[form],
                           text=text_of(data["message"])[:8000])
                for source_key, key in (("senderName", "fromName"), ("sender", "from")):
                    if isinstance(source.get(source_key), str):
                        row[key] = source[source_key]
                messages.append(row)
    limit = 240 if history else 24
    detail = dict(messages=messages[-limit:], messagesTotal=len(messages), truncated=len(messages) > limit,
                  delegations=delegations)
    for key, value in (("descriptor", descriptor), ("initialPrompt", initial), ("lastReply", last)):
        if value is not None:
            detail[key] = value
    return detail, list(members.values())
