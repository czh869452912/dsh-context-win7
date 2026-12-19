"""Compare the tracked browser artifacts with the pinned npm tarball, without extracting or executing it."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import tarfile


ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.97.0"
GIT_HEAD = "eeb3499426b31a154b031635946547040aa0564e"
INTEGRITY = "sha512-cCX4vHe2SFwi/TBVKYkaEs0NWjwxS4qGXV88r04jWX/xF1mQ+ecuwGaAu+RXfoKCTBvsalan+XrPeoX7kKeJ/Q=="


def verify(archive):
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(archive.read_bytes()).digest()).decode("ascii")
    if integrity != INTEGRITY:
        raise ValueError("npm dist.integrity mismatch")
    project = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    receipt = project["dsh"]["webArtifacts"]
    release = set(project["dsh"]["release"]["files"])
    with tarfile.open(str(archive), "r:gz") as npm:
        original = json.loads(npm.extractfile("package/package.json").read().decode("utf-8"))
        if (original["version"] != VERSION or project["version"].split("+")[0] != VERSION
                or original["name"] != project["name"] or original["name"] != "dsh-context"):
            raise ValueError("package identity mismatch")
        for key, value in original["dsh"]["client"].items():
            if project["dsh"]["client"].get(key) != value:
                raise ValueError("upstream client dependency changed: " + key)
        files = {"lib/client.js": "client/client.js", "LICENSE": "LICENSE",
                 "icon.svg": "icon.svg", "cordis.patch.yml": "cordis.patch.yml"}
        for entry in npm.getmembers():
            if entry.isfile() and entry.name.startswith("package/locale/") and entry.name.endswith(".json"):
                files[entry.name[8:]] = entry.name[8:]
        for source, target in files.items():
            if target not in release or npm.extractfile("package/" + source).read() != (ROOT / target).read_bytes():
                raise ValueError("local file differs from upstream or missing from release: " + target)
    for name, digest in receipt["files"].items():
        if name not in release or hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest:
            raise ValueError("invalid Web artifact receipt: " + name)
    print(json.dumps(dict(version=VERSION, gitHead=GIT_HEAD, integrity=integrity, identical=len(files),
                          target=receipt["targetUpstream"], files=receipt["files"]), indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="dsh-context-" + VERSION + ".tgz from registry.npmjs.org")
    verify(parser.parse_args().archive)
