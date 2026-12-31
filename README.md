# Savdogar

English | [Русский](README.ru.md) | [Ўзбекча](README.uz.md)

A Telegram bot with a Mini App for running a small shop: barcode sales, stock, FIFO cost, debts, returns and daily reports. One installation is one shop. Interface: Uzbek (Cyrillic, Latin) and Russian.

**This is not a fiscal cash register.** It does not print fiscal receipts, report to tax authorities or replace any legally required equipment.

<p>
  <img src="docs/sale.png" width="260" alt="Sale">
  <img src="docs/products.png" width="260" alt="Products">
  <img src="docs/reports.png" width="260" alt="Reports">
</p>

## Install on Railway

<!-- DEPLOY BUTTON: fill in after the template is published. Do not invent a link. -->
> **Deploy button: to be added after the template is published.**

1. Create a bot in [@BotFather](https://t.me/BotFather) and copy its token.
2. Deploy the template (or this repository) and set `BOT_TOKEN`.
3. Open your bot and press `/start`. To become the owner, send it the value of `OWNER_CODE` from your service variables. If the variable is empty, the bot creates a code itself and prints it in the logs. Alternatively, set `OWNER_ID` in advance.

The bot sets the webhook and the menu button itself.

## Variables

| Variable | Required | Meaning |
|---|---|---|
| `BOT_TOKEN` | yes | token from @BotFather |
| `WEBHOOK_SECRET` | recommended | 16–256 characters `A-Za-z0-9_-`; if empty it is derived from the token |
| `OWNER_CODE` | recommended | code that makes the sender the owner, 12–64 characters `A-Za-z0-9_-`; if empty, see the logs |
| `OWNER_ID` | no | Telegram ID of the owner |
| `TZ` | no | shop time zone, default `Asia/Tashkent` |
| `PUBLIC_URL` | outside Railway | `https://...` address of the service |
| `DATA_DIR` | no | database folder (`/data` in Docker) |
| `PORT` | no | default `8080` |
| `DEV_MODE` | no | `1` = login without Telegram, localhost only; refuses to start on Railway. Never put it behind a reverse proxy |

## Creating the Railway template (for the repository maintainer)

1. New project → Deploy from GitHub repo → this repository (the Dockerfile is detected automatically; port `8080`).
2. Attach a **volume** to the service with mount path `/data`. Without it data is lost on every redeploy.
3. Settings → Networking → Generate Domain.
4. Variables: `BOT_TOKEN` (empty, the user fills it in), `WEBHOOK_SECRET=${{secret(32)}}`, `OWNER_CODE=${{secret(20)}}`, `TZ=Asia/Tashkent`, `PORT=8080`.
5. Settings → set Healthcheck Path to `/health` and enable **Serverless**, then redeploy. Keep one replica.
6. Project Settings → Generate Template from Project, check the volume, domain and variables, publish.
7. Replace the placeholder above with the button Railway gives you.

Then test the template from scratch: install, sell, wait for sleep, wake, redeploy, check the data is still there.

## Sellers: what they can and cannot do

- A seller returns only their own receipts of the same day; the owner is told about each such return.
- A seller's discount is limited by a percentage in the settings (10% by default) and never goes below cost. After three refusals in a day the owner gets a warning; after ten, discounts are closed for that seller until the next day.
- Receipts show the discount, and who made each return. The debt history shows who accepted each payment.

## Backups and restore

- **Close day** sends the owner a report and a copy of the database. The report lists products that are running out. Missed days are sent at the next start or the first visit of a new day.
- `/backup` sends a copy at any moment.
- Restore: send the `.db` file to the bot and confirm. The file is checked; a safety copy of the current database is kept in `/data/backups`; whoever restores stays the owner. Disabled sellers do not regain access and old invites stop working.
- Excel: `/export` sends the products; send an `.xlsx` back to import. You see a preview first. Stock and cost of existing products are not changed by import.

The Telegram bot API lets a bot download files up to 20 MB, so a database larger than that is sent as `.db.gz`. The bot accepts this file for restore too, up to 100 MB unpacked.

## Railway Free limits

Checked against the Railway documentation when this was written; check current terms.

- $5 of usage per month, no card; 0.5 GB RAM, 0.5 GB volume. When the credit runs out the service stops until the next month.
- With Serverless on, the service sleeps after 5–10 minutes without outbound traffic. The first request may take longer or fail with 502; the Mini App retries by itself.
- Nothing runs while it sleeps: there is no schedule. The exchange rate is asked for on the first opening of the day.

## Development

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install --require-hashes -r requirements.txt && pip install -r requirements-dev.txt
python -m pytest -q
node --test tests/js/*.test.js
DEV_MODE=1 python -m app    # the exact link with a one-time key is printed in the console
```

## License

MIT, see [LICENSE](LICENSE). Third-party files: [THIRD_PARTY.md](THIRD_PARTY.md).
