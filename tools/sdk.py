"""Verify the bundled SDK, or refresh it from an independently pinned ZIP."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "local" / "alex-sdk"
LOCK = ROOT / "sdk.lock.json"
MODULE = "github.com/open-alex/alex-sdk"
FILES = ("go.mod", "serve.go", "types.go")


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(path, expected):
    raw = path.read_bytes()
    require(sha(raw) == expected, "SDK ZIP digest mismatch")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = archive.namelist()
        require(len(set(names)) == len(names), "duplicate ZIP member")
        runtime = {n for n in names if n.endswith(".go") and not n.endswith("_test.go")}
        require(runtime == {"alex-sdk/" + n for n in FILES if n.endswith(".go")},
                "SDK layout changed, review the runtime files first")
        version = archive.read("alex-sdk/VERSION").decode().strip()
        require(re.fullmatch(r"v0\.0\.0-local\.[1-9][0-9]*", version), "unexpected local version")
        files = {n: archive.read("alex-sdk/" + n) for n in FILES}
    require(files["go.mod"].splitlines()[0] == ("module " + MODULE).encode(), "wrong module")
    return files, version


def metadata(files, version, digest):
    return dict(module=MODULE, version=version, zip_sha256=digest,
                files={n: sha(data) for n, data in files.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    check.add_argument("archive", type=Path, nargs="?")
    update = commands.add_parser("update")
    update.add_argument("archive", type=Path)
    update.add_argument("sha256")
    args = parser.parse_args()

    require(not SDK.parent.is_symlink() and not SDK.is_symlink(), "unexpected SDK path")
    require(all(p.name in FILES and p.is_file() and not p.is_symlink()
                for p in SDK.iterdir()), "unexpected SDK entry")
    mod = ROOT / "go.mod"
    text = mod.read_text(encoding="utf-8")
    pattern = r"^require " + re.escape(MODULE) + r" (\S+)$"
    versions = re.findall(pattern, text, re.MULTILINE)
    require(len(versions) == 1 and ("replace " + MODULE + " => ./local/alex-sdk") in text.splitlines(),
            "unexpected go.mod binding")
    version, = versions
    if args.command == "update":
        files, version = snapshot(args.archive, args.sha256)
        lock = metadata(files, version, args.sha256)
        for name, data in files.items():
            (SDK / name).write_bytes(data)
        mod.write_text(re.sub(pattern, "require " + MODULE + " " + version, text,
                              flags=re.MULTILINE), encoding="utf-8")
        LOCK.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    lock = json.loads(LOCK.read_bytes())
    digest = lock["zip_sha256"]
    require(re.fullmatch("[0-9a-f]{64}", digest), "bad digest")
    files = {n: (SDK / n).read_bytes() for n in FILES}
    require(lock == metadata(files, version, digest), "SDK lock mismatch")
    if args.archive:
        require(snapshot(args.archive, digest) == (files, version), "SDK source mismatch")
    print("SDK verified", MODULE, version, digest)


if __name__ == "__main__":
    main()
