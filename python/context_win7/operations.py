"""Project durable tool results and background job transitions."""
import re


FILE_TOOLS = {
    "read":"read", "read_file":"read", "read_image":"read", "grep":"search", "glob":"search",
    "fs_search":"search", "write":"write", "write_file":"write", "edit":"write", "edit_file":"write",
    "str_replace_editor":"write", "apply_patch":"write",
}
COMMAND_TOOLS = {"bash", "pwsh", "shell", "run_code"}
ACK = re.compile(r"(?:^|\n)(?:started background job \S+|\[still running after \d+ms; moved to background job [^\]\n]+\](?:\nThe command keeps running in the background\.[^\n]*)?)\s*$")
EXIT = re.compile(r"(?:^|\n)\[(?:exit code: |Command finished with exit code |shell exited: code )(\d+)\](?:\n|$)")
SIGNAL = re.compile(r"(?:^|\n)\[(?:shell )?killed by signal: ([^\]\n]+)\](?:\n|$)")
FLAGS = {
    "outTruncated": r"(?m)^\[output truncated; ",
    "stderr": r"(?m)^\[stderr\]$",
    "timedOut": r"(?m)^\[(?:timed out after \d+ms|Command timed out or OOM)\]$",
    "stopped": r"(?m)^\[(?:stopped: [^\]\n]+|shell exited)\]$",
    "denied": r"(?m)^\[sandbox: file access denied under [^\]\n]+\]$",
}


def lines(text):
    return text.count("\n") + int(not text.endswith("\n")) if isinstance(text, str) and text else 0


def file_operations(tool, args, event, error, meta=None):
    kind = FILE_TOOLS.get(tool)
    if not kind:
        return []
    if tool == "str_replace_editor" and args.get("command") == "view":
        kind = "read"
    stamp = dict(seq=event["seq"], time=event["time"], tool=tool, kind=kind, err=error, added=0, removed=0)
    raw_path = args.get("path")
    path = next((args[key] for key in ("file_path", "filePath", "path") if isinstance(args.get(key), str) and args[key]), None)
    meta = meta if isinstance(meta, dict) else {}
    if kind == "search":
        pattern, include = args.get("pattern"), args.get("include")
        detail = (pattern + (" ("+include+")" if isinstance(include, str) and include else "")) if isinstance(pattern, str) and pattern else None
        path = path or detail and pattern
        hits = []
        if meta.get("truncated") is False:
            if meta.get("shape") == "paths" and isinstance(meta.get("paths"), list):
                hits = [(p, 0) for p in meta["paths"] if isinstance(p, str) and p]
            if meta.get("shape") == "matches" and isinstance(meta.get("files"), list):
                hits = [(r["path"], len(r["matches"])) for r in meta["files"] if isinstance(r, dict)
                        and isinstance(r.get("path"), str) and r["path"] and isinstance(r.get("matches"), list)]
        rows = []
        if path and not any(p == path for p, _ in hits):
            row = dict(stamp, path=path)
            if not raw_path:
                row["pattern"] = True
            elif detail:
                row["detail"] = detail
            rows.append(row)
        for target, count in hits:
            row = dict(stamp, path=target)
            if detail:
                row["detail"] = detail
            if count:
                row["hits"] = count
            rows.append(row)
        return rows
    if not path:
        return []
    stamp["path"] = path
    if kind == "read":
        offset, read = meta.get("offset"), meta.get("lines")
        limit = args.get("limit")
        if isinstance(meta.get("path"), str) and type(offset) in (int, float) and offset >= 1 and isinstance(read, list) and read:
            stamp["read"] = dict(start=offset, count=len(read))
        elif type(limit) in (int, float) and 0 < limit < float("inf"):
            stamp["read"] = dict(count=int(limit), est=True)
    elif tool in ("edit", "edit_file"):
        stamp.update(added=lines(args.get("new_string")), removed=lines(args.get("old_string")))
    elif tool in ("write", "write_file"):
        stamp["added"] = lines(args.get("content"))
    elif tool == "str_replace_editor":
        command = args.get("command")
        stamp["added"] = lines(args.get("file_text" if command == "create" else "new_str"))
        stamp["removed"] = lines(args.get("old_str")) if command == "str_replace" else 0
    return [stamp]


def command_record(name, args, event, code_mode=False, max_chars=4096):
    cmd = args.get("code" if name == "run_code" else "command")
    if name not in COMMAND_TOOLS or not isinstance(cmd, str) or not cmd:
        return None
    row = dict(seq=event["seq"], time=event["time"], start=event["time"], tool=name,
               status="running", err=False, cmd=cmd[:max_chars])
    for key, dest in (("description","description"), ("workdir","cwd"), ("sandbox_permissions","sandbox")):
        if isinstance(args.get(key), str) and args[key]:
            row[dest] = args[key]
    for key in ("turn", "step"):
        number = event["data"].get(key)
        if type(number) in (int, float) and 0 <= number <= 2**53-1 and int(number) == number:
            row[key] = int(number)
    if len(cmd) > max_chars:
        row["cmdTruncated"] = True
    if type(args.get("timeoutMs")) in (int, float) and 0 < args["timeoutMs"] < float("inf"):
        row["timeoutMs"] = args["timeoutMs"]
    if args.get("run_in_background") is True:
        row["background"] = True
    if code_mode:
        row["codeMode"] = True
    return row


def settle_result(row, event, blocks, error, ptc=False):
    texts = [b["text"] for b in blocks if isinstance(b, dict) and isinstance(b.get("text"), str)]
    tail = texts[-1] if texts else ""
    row["err"] = error
    if not ptc:
        row["resultSeq"] = event["seq"]
    if texts:
        row["outChars"] = sum(len(t.encode("utf-16-le", "surrogatepass")) // 2 for t in texts)
    if ACK.search(tail):
        row["background"] = True
        return
    if row["status"] != "running":
        return
    for key, pattern in FLAGS.items():
        if re.search(pattern, tail):
            row[key] = True
    signal, exit_code = SIGNAL.search(tail), EXIT.search(tail)
    if signal:
        row["signal"] = signal[1]
    elif exit_code:
        row["exit"] = int(exit_code[1])
    if signal or row.get("stopped"):
        row["status"] = "killed"
    elif exit_code:
        row["status"] = "completed" if row["exit"] == 0 else "failed"
    elif error or row.get("timedOut") or row.get("denied"):
        row["status"] = "failed"
    else:
        row["status"] = "completed"
        if row["tool"] != "run_code":
            row.update(exit=0, exitInferred=True)
    row.update(end=event["time"], derived=True)


def job_event(row, kind, data):
    if kind == "job/registered":
        if type(data.get("startedAt")) in (int, float):
            row["start"] = data["startedAt"]
        return
    status, end = data.get("status"), data.get("finishedAt")
    if status not in ("completed", "failed", "killed") or type(end) not in (int, float):
        return
    detail = data.get("detail") if isinstance(data.get("detail"), str) else ""
    code = re.search(r"(?:^|;\s*)exit code: (\d+)\b", detail)
    signal = re.search(r"(?:^|;\s*)signal: ([^;]+)", detail)
    if code:
        row["exit"] = int(code[1])
        if status == "completed" and row["exit"]:
            status = "failed"
    if signal:
        row["signal"] = signal[1].strip()
    row.update(status=status, end=end)
    row.pop("derived", None)
    row.pop("exitInferred", None)
