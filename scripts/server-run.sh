#!/bin/sh
# Run by cron on the server every 10 minutes: the same steps as .github/workflows/run.yml.
# Settings come from ./.env; ./state is a clone of the private watchbot-state repo.
set -u
cd "$(dirname "$0")/.."

git pull -q --ff-only || echo "code update failed; running the current version"
git -C state pull -q --rebase || exit 1

status=0
uv run --frozen --no-dev python -m watchbot run-once --state-dir state || status=$?

# Save state.json. The webhook commits users.json meanwhile: take its commits, then push ours on top.
cd state
git add state.json 2>/dev/null || exit $status
git diff --cached --quiet && exit $status
git commit -qm "state $(date -u +%FT%TZ)"
for attempt in 1 2 3; do
  git pull -q --rebase && git push -q && exit $status
  sleep 5
done
exit 1
