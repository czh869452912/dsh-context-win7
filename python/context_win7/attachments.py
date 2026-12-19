"""Give referenced immutable images a path with a browser-recognizable suffix."""
from collections import OrderedDict
import hashlib
import os
from pathlib import Path
import shutil
import tempfile

from dsh.typert.remote import RemoteError


EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico", ".svg"}


def adapt_session_images(ctx):
    """Bridge the released r3 command's missing nested-reference support.

    Keep the Session Remote and its access checks in charge. Only the affected
    command instance is adapted, for exactly the lifetime of this injection.
    """
    commands = getattr(ctx.get("sessionController"), "commands", None)
    read = getattr(commands, "attachment", None)
    if not callable(read) or not hasattr(commands, "__dict__"):
        return
    previous = vars(commands).get("attachment")

    async def attachment(request):
        try:
            return await read(request)
        except KeyError as error:
            if error.args != ("attachmentId",) or "attachmentId" in request or "attachment" not in request:
                raise
        # v0.2.2-r3 raises KeyError after checking session access. A current
        # host handles the original request above without a second call.
        ref = request["attachment"]
        identity = ref.get("attachmentId") if isinstance(ref, dict) else None
        if not isinstance(identity, str) or not identity:
            raise RemoteError("session/attachment-invalid", "Invalid image reference.",
                              dict(reason="INVALID_ATTACHMENT_REF"))
        result = await read(dict(request, attachmentId=identity))
        stored = result["attachment"]
        if any(key not in ref or isinstance(ref[key], bool) or ref[key] != stored.get(key)
               for key in ("attachmentId", "mediaType", "width", "height", "bytes")):
            raise RemoteError("session/attachment-invalid", "Image metadata does not match its reference.",
                              dict(reason="INVALID_ATTACHMENT_REF"))
        return result

    def restore():
        if vars(commands).get("attachment") is attachment:
            if previous is None:
                del commands.attachment
            else:
                commands.attachment = previous

    commands.attachment = attachment
    ctx.disposable(restore)


def referenced_attachment(events, wanted):
    for event in events:
        stack = [(event["data"], 0)]
        while stack:
            value, depth = stack.pop()
            if depth > 8:
                continue
            if isinstance(value, list):
                stack.extend((item, depth+1) for item in reversed(value))
            elif isinstance(value, dict):
                kind = value.get("type", value.get("kind"))
                ref = value.get("attachment")
                if kind in ("image", "file") and isinstance(ref, dict) and ref.get("attachmentId") == wanted:
                    return kind, ref
                stack.extend((v, depth+1) for v in reversed(list(value.values())))
    return None


class ImagePreviews:
    def __init__(self):
        self.directory = None
        self.paths = OrderedDict()

    def path(self, source, ref):
        suffix = Path(str(ref.get("name") or "").replace("\\", "/")).suffix.lower()
        if suffix not in IMAGE_SUFFIXES:
            suffix = EXTENSIONS.get(ref.get("mediaType"))
        if suffix is None:
            return None
        if self.directory is None:
            self.directory = tempfile.TemporaryDirectory(prefix="dsh-context-previews-")
        name = hashlib.sha256(os.fsencode(source)).hexdigest() + suffix
        path = Path(self.directory.name) / name
        if not path.is_file():
            with tempfile.NamedTemporaryFile(dir=self.directory.name, delete=False) as file:
                temporary = Path(file.name)
            try:
                shutil.copyfile(source, str(temporary))
                os.replace(str(temporary), str(path))
            finally:
                temporary.unlink(missing_ok=True)
        self.paths[name] = path
        self.paths.move_to_end(name)
        if len(self.paths) > 512:
            _, old = self.paths.popitem(last=False)
            try:
                old.unlink(missing_ok=True)
            except OSError:
                pass
        return str(path)

    def close(self):
        if self.directory is not None:
            self.directory.cleanup()
            self.directory = None
        self.paths.clear()
