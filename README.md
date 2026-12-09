# watchbot

A private Telegram bot that polls data sources on a schedule from GitHub Actions and notifies approved users.

- **Watchers:** `spareeat` (alerts when your favourite stores have a basket); `yad2` is planned.
- **How it runs:** in two parts.
  - **Replies (instant):** Telegram sends each message to a serverless function on Vercel ([api/telegram.py](api/telegram.py)). It runs only when a message arrives, then saves `users.json` in a private repo.
  - **Checks (every ~10 minutes):** a GitHub Actions job runs each watcher that's due, sends the alerts and saves `state.json` in the same private repo.
- **State:** two files, each written by only one part, so they never overwrite each other's changes.
  - `users.json`: users, access requests and their stores. Written by the webhook.
  - `state.json`: alerts already sent, watcher status and store names. Written by the job.

## Local development
```sh
cp .env.example .env              # fill in TELEGRAM_TOKEN and ADMIN_IDS
uv run pytest
uv run python -m watchbot run-once --state-dir state             # real run, state files in ./state
uv run python -m watchbot run-once --state-dir state --dry-run   # print instead of sending
uv run python -m watchbot run-once --only spareeat --force       # run one watcher now
```

## One-time setup
1. **Bot:** in Telegram, talk to @BotFather, send `/newbot`, and copy the token.
2. **Your Telegram ID:** message @userinfobot. That number goes in `ADMIN_IDS`.
3. **Repos:**
   - `watchbot` (public) for this code. Public repos get free unlimited Actions minutes.
   - `watchbot-state` (private, empty, with a README so it has a branch) for the state files.
4. **Token for the state repo:** in GitHub, go to Settings → Developer settings → Fine-grained tokens. Give access only to `watchbot-state`, with Contents: Read and write.
5. **GitHub secrets:** in `watchbot`, go to Settings → Secrets and variables → Actions, and add `TELEGRAM_TOKEN`, `ADMIN_IDS` and `STATE_REPO_TOKEN`. Add `SPAREEAT_EMAIL` and `SPAREEAT_PASSWORD` to turn on the SpareEat watcher.
6. **Webhook secret:** run `openssl rand -hex 32`. Put the result in `.env` as `WEBHOOK_SECRET`.
7. **Vercel:**
   1. Sign up at vercel.com with GitHub, then Add New → Project → import `watchbot`. Keep the default settings.
   2. In the project, go to Settings → Environment Variables. Add `TELEGRAM_TOKEN`, `ADMIN_IDS`, `SPAREEAT_EMAIL`, `SPAREEAT_PASSWORD`, `STATE_REPO_TOKEN`, `WEBHOOK_SECRET`, and `STATE_REPO` (`<your GitHub user>/watchbot-state`).
   3. Deployments → the latest one → ⋯ → Redeploy, so it gets the variables.
   4. Open `https://<project>.vercel.app/api/telegram` in a browser. It must show "watchbot webhook is running".
8. **Connect Telegram to Vercel:** run `uv run python -m watchbot set-webhook https://<project>.vercel.app/api/telegram`.
9. **First run:** push the code, then go to Actions → watchbot → Run workflow. Send `/start` to your bot. It replies at once.

## Adding a watcher
Subclass `Watcher` in `watchbot/watchers/`:
- Set `name`, `description` and `interval`.
- Implement `fetch()` so it returns every current `Item` with a stable `key`.

Then register it in `watchers/__init__.py`. The runner handles deduplication, subscribers and failure alerts.
