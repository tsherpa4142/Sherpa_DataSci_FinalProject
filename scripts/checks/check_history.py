"""Check tracked Git blobs for local state, large artifacts, and common credential formats."""
import re
from pathlib import PurePosixPath
from subprocess import check_output

LIMIT = 2_000_000
FORBIDDEN_DIRS = {".local-db", ".runtime", ".venv", ".venv-model", "venv", "node_modules", "weights", "exports", "cache"}
FORBIDDEN_SUFFIXES = {".pem", ".key", ".pt", ".pth", ".ckpt", ".safetensors", ".zip", ".csv", ".gpkg", ".sqlite", ".dump"}
CREDENTIAL = re.compile(rb"(?:gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{30,}|hf_[A-Za-z0-9]{24,}|sb_secret_[A-Za-z0-9_-]{20,}|sk-(?:proj-)?[A-Za-z0-9_-]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|eyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{16,})")


def git(*args):
    """Run a read-only Git command and return its output as bytes."""
    return check_output(["git", *args])


def main():
    """Inspect blobs reachable from local refs and report any disallowed artifacts."""
    bad = []
    checked = 0
    for line in git("rev-list", "--objects", "--all").decode().splitlines():
        sha, _, name = line.partition(" ")
        if not name or git("cat-file", "-t", sha).strip() != b"blob":
            continue
        path = PurePosixPath(name)
        if (set(path.parts) & FORBIDDEN_DIRS or path.suffix in FORBIDDEN_SUFFIXES
                or path.name.startswith(".env") and path.name != ".env.example"):
            bad.append((name, "forbidden artifact"))
        if int(git("cat-file", "-s", sha)) > LIMIT:
            bad.append((name, "large blob"))
        elif CREDENTIAL.search(git("cat-file", "blob", sha)):
            bad.append((name, "possible credential"))
        checked += 1
    for item, reason in sorted(set(bad)):
        print(f"{reason}: {item}")
    print(f"Checked {checked} historical Git blobs.")
    return int(bool(bad))


if __name__ == "__main__":
    raise SystemExit(main())
