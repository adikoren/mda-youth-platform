#!/usr/bin/env bash
# Build the release artifact for one commit: backend code, migrations and the frontend build.
# Run on your Mac from the project folder, after the commit is pushed:
#   bash scripts/build-release.sh [commit]        # default: HEAD
# Output: <OUT>/mda-release-<sha>.tar.gz and its .sha256 (OUT defaults to ./release-out, git-ignored).
set -euo pipefail
ROOT="$(git rev-parse --show-toplevel)"
COMMIT="$(git -C "$ROOT" rev-parse --verify "${1:-HEAD}")"
SHORT="${COMMIT:0:12}"
OUT="${OUT:-$ROOT/release-out}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

mkdir -p "$OUT" "$WORK/stage"
git -C "$ROOT" archive "$COMMIT" backend/app backend/migrations backend/alembic.ini backend/requirements.txt | tar -x -C "$WORK/stage" --strip-components=1
git -C "$ROOT" archive "$COMMIT" frontend | tar -x -C "$WORK"
( cd "$WORK/frontend" && npm ci --no-audit --no-fund >/dev/null && npm run build >/dev/null )
cp -R "$WORK/frontend/dist" "$WORK/stage/web"

TARGET="$(ls "$WORK/stage/migrations/versions" | grep -oE '^[0-9]{4}' | sort | tail -1)"
{
  echo "COMMIT=$COMMIT"
  echo "TARGET_MIGRATION=$TARGET"
  echo "BUILT_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
} > "$WORK/stage/RELEASE"

NAME="mda-release-$SHORT.tar.gz"
xattr -cr "$WORK/stage" 2>/dev/null || true
COPYFILE_DISABLE=1 tar -C "$WORK/stage" --no-xattrs --no-mac-metadata -czf "$OUT/$NAME" .
( cd "$OUT" && shasum -a 256 "$NAME" > "$NAME.sha256" )
echo "built $OUT/$NAME (target migration $TARGET)"
cat "$OUT/$NAME.sha256"
