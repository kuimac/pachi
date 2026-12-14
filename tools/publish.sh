#!/usr/bin/env bash
# 分析結果を HTML/ に反映する。
#   ./tools/publish.sh "msg"                 # build + commit + push（増分）
#   ./tools/publish.sh "msg" --build-only    # HTML生成のみ（commit/pushしない）
#   ./tools/publish.sh "msg" --full          # 全HTML再生成して push
#   ./tools/publish.sh "msg" --incremental   # 明示的に増分（既定）
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

MSG=""
BUILD_ONLY=0
FULL=0
INCREMENTAL=1
ARGS=()
for a in "$@"; do
  case "$a" in
    --build-only) BUILD_ONLY=1 ;;
    --full) FULL=1; INCREMENTAL=0 ;;
    --incremental) INCREMENTAL=1; FULL=0 ;;
    --push-only)
      echo "use normal publish without --build-only to push" >&2
      exit 2
      ;;
    *)
      if [[ -z "$MSG" ]]; then MSG="$a"; else ARGS+=("$a"); fi
      ;;
  esac
done

if [[ -z "$MSG" ]]; then
  echo "usage: ./tools/publish.sh \"Analyze <店舗> <YYYY-MM-DD> <mode>\" [--build-only|--full|--incremental]" >&2
  exit 2
fi

PY=python3
if [[ -x "$ROOT/.venv/bin/python" ]]; then
  PY="$ROOT/.venv/bin/python"
fi

"$PY" tools/update_guide_installs.py

BUILD_ARGS=()
if [[ "$FULL" -eq 1 ]]; then
  BUILD_ARGS+=(--full)
else
  BUILD_ARGS+=(--incremental)
fi
"$PY" tools/build_html.py "${BUILD_ARGS[@]}"

if [[ "$BUILD_ONLY" -eq 1 ]]; then
  echo "build-only: skipped commit/push. Pages local HTML/ updated."
  exit 0
fi

if git diff --quiet && git diff --cached --quiet && [[ -z "$(git ls-files --others --exclude-standard)" ]]; then
  echo "no changes to publish"
  exit 0
fi

git add -A
if git diff --cached --name-only | grep -E '(^|/)\.env$|\.pem$|credentials\.json$|(^|/)プレイ履歴\.local\.md$|\.local\.md$|\.ck$' >/dev/null; then
  echo "refusing to commit secret/personal-like files" >&2
  git reset >/dev/null
  exit 1
fi
if git diff --cached -U0 | grep -E '^\+.*(/Users/[^/]+/|@gmail\.com|JSESSIONID)' >/dev/null; then
  echo "refusing to commit personal path / email / session cookie content" >&2
  git reset >/dev/null
  exit 1
fi

git commit -m "$(cat <<EOF
${MSG}

EOF
)"

git push -u origin HEAD

BRANCH="$(git rev-parse --abbrev-ref HEAD)"
echo "pushed ${BRANCH}. Pages: https://kuimac.github.io/pachi/"
