# watchbot

A private Telegram bot that polls data sources on a schedule from GitHub Actions and notifies approved users.

- **Watchers:** `spareeat` (alerts when your favourite stores have a basket); `yad2` is planned.
- **How it runs:** every ~10 minutes, one run does three things:
  1. Handles the bot messages that arrived since the last run.
  2. Runs each watcher that's due.
  3. Saves `state.json` to a private repo.

## Local development
```sh
cp .env.example .env              # fill in TELEGRAM_TOKEN and ADMIN_IDS
uv run pytest
uv run python -m watchbot run-once --state local-state.json            # real run
uv run python -m watchbot run-once --state local-state.json --dry-run  # print instead of sending
uv run python -m watchbot run-once --only spareeat --force              # run one watcher now
```

## One-time setup
1. **Bot:** in Telegram, talk to @BotFather, send `/newbot`, and copy the token.
2. **Your Telegram ID:** message @userinfobot. That number goes in `ADMIN_IDS`.
3. **Repos:**
   - `watchbot` (public) for this code. Public repos get free unlimited Actions minutes.
   - `watchbot-state` (private, empty, with a README so it has a branch) for the state file.
4. **Token for the state repo:** in GitHub, go to Settings → Developer settings → Fine-grained tokens. Give access only to `watchbot-state`, with Contents: Read and write.
5. **Secrets:** in `watchbot`, go to Settings → Secrets and variables → Actions, and add `TELEGRAM_TOKEN`, `ADMIN_IDS` and `STATE_REPO_TOKEN`. Add `SPAREEAT_EMAIL` and `SPAREEAT_PASSWORD` to turn on the SpareEat watcher.
6. **First run:** push the code, then go to Actions → watchbot → Run workflow. Send `/start` to your bot. It replies on the next run.

## Adding a watcher
Subclass `Watcher` in `watchbot/watchers/`:
- Set `name`, `description` and `interval`.
- Implement `fetch()` so it returns every current `Item` with a stable `key`.

Then register it in `watchers/__init__.py`. The runner handles deduplication, subscribers and failure alerts.
