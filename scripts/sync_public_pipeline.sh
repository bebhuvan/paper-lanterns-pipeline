#!/usr/bin/env bash
# Deterministically sync committed non-library/ commits from Paper Lanterns New
# to public https://github.com/bebhuvan/paper-lanterns-pipeline with multi-layer secret gates.
# Run ONLY when explicitly requested by the owner ("push", "sync public repo", "take live").
set -euo pipefail

SRC_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PUB_REPO="bebhuvan/paper-lanterns-pipeline"

PUB_DIR="$(mktemp -d /tmp/pl-pipeline-pub.XXXXXX)"
PATCH_DIR="$(mktemp -d /tmp/pl-patches.XXXXXX)"
trap 'rm -rf "$PUB_DIR" "$PATCH_DIR"' EXIT

echo "==> [1/6] Cloning public $PUB_REPO..."
gh repo clone "$PUB_REPO" "$PUB_DIR" -- --quiet

PUB_SUBJECT="$(git -C "$PUB_DIR" log -1 --format='%s')"
BASE_SHA="$(git -C "$SRC_REPO" log --fixed-strings --grep="$PUB_SUBJECT" -n 1 --format='%H')"
if [[ -z "$BASE_SHA" ]]; then
  echo "ERROR: Could not locate matching base commit in local repo for public HEAD: $PUB_SUBJECT" >&2
  exit 1
fi
echo "Matched public HEAD ('$PUB_SUBJECT') -> local $BASE_SHA"

echo "==> [2/6] Exporting committed non-library/ patches ($BASE_SHA..HEAD)..."
git -C "$SRC_REPO" format-patch -o "$PATCH_DIR" "${BASE_SHA}..HEAD" -- . ':!library' >/dev/null
patch_count=$(find "$PATCH_DIR" -name '*.patch' | wc -l)
echo "Generated $patch_count non-library commit patch(es)"

if (( patch_count > 0 )); then
  git -C "$PUB_DIR" am --quiet "$PATCH_DIR"/*.patch
fi

echo "==> [3/6] Verifying byte-for-byte tree parity (excluding library/) and blank .env.example..."
python3 - "$SRC_REPO" "$PUB_DIR" <<'PY'
import hashlib, subprocess, sys
from pathlib import Path

src, pub = Path(sys.argv[1]), Path(sys.argv[2])
src_files = [
    f for f in subprocess.check_output(["git", "-C", str(src), "ls-files"], text=True).splitlines()
    if not f.startswith("library/")
]
pub_files = subprocess.check_output(["git", "-C", str(pub), "ls-files"], text=True).splitlines()
assert set(src_files) == set(pub_files), (
    f"File mismatch: only_local={set(src_files)-set(pub_files)}, only_public={set(pub_files)-set(src_files)}"
)
for rel in src_files:
    assert not rel.startswith("library/"), rel
    if rel.startswith(".env"):
        assert rel == ".env.example", f"Forbidden env file tracked: {rel}"
    h_src = hashlib.sha256((src / rel).read_bytes()).hexdigest()
    h_pub = hashlib.sha256((pub / rel).read_bytes()).hexdigest()
    assert h_src == h_pub, f"SHA-256 mismatch on {rel}"

for line in (pub / ".env.example").read_text(encoding="utf-8").splitlines():
    s = line.strip()
    if s and not s.startswith("#"):
        k, v = s.split("=", 1)
        assert v == "", f".env.example key {k} has a non-empty value!"
print(f"Tree parity OK: {len(pub_files)} tracked files, 0 library/ files, .env.example 100% blank.")
PY

echo "==> [4/6] Verifying zero local .env secret values appear in any git object..."
python3 - "$SRC_REPO/.env" "$PUB_DIR" <<'PY'
import subprocess, sys
from pathlib import Path

env_path, pub = Path(sys.argv[1]), Path(sys.argv[2])
secrets = []
if env_path.is_file():
    for line in env_path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        _, val = s.split("=", 1)
        val = val.strip().strip('"').strip("'")
        if len(val) >= 6 and not val.startswith("/"):
            secrets.append(val.encode("utf-8"))

revs = subprocess.check_output(["git", "-C", str(pub), "rev-list", "--objects", "--all"], text=True).splitlines()
shas = [r.split(" ", 1)[0] for r in revs if r]
proc = subprocess.Popen(
    ["git", "-C", str(pub), "cat-file", "--batch"],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
)
blob_stream, _ = proc.communicate(("\n".join(shas) + "\n").encode("utf-8"))
for secret in secrets:
    if secret in blob_stream:
        raise SystemExit("ABORT: A secret value from local .env was found inside git objects!")
print(f"Verified {len(secrets)} local .env secret value(s) against {len(shas)} git objects: 0 matches.")
PY

echo "==> [5/6] Scanning full git history and directory with gitleaks..."
gitleaks git --redact --no-banner --exit-code 1 "$PUB_DIR"
gitleaks dir --redact --no-banner --exit-code 1 "$PUB_DIR"

if (( patch_count == 0 )); then
  echo "==> [6/6] Public repository is already up to date."
else
  echo "==> [6/6] Pushing fast-forward to $PUB_REPO..."
  git -C "$PUB_DIR" push origin main
fi
