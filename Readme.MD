# BookMyShow-Notifier

BookMyShow Notifier is a Telegram Bot that helps users get notified when movie tickets are listed.

![Main screen](https://raw.githubusercontent.com/tejaswankalluri/BookMyShow-Notifier/main/docs/screen.png)

Telegram bot: [@notifymyshowbot](https://t.me/notifymyshowbot)

## Technology

- Python 3.12 (managed with [uv](https://docs.astral.sh/uv/))
- `python-telegram-bot` — long polling (no public webhook/HTTPS needed)
- `curl-cffi` — browser-fingerprint transport for the BookMyShow API
  (replaces the old headless-Chromium Puppeteer scraper)
- SQLite (via `aiosqlite`) — replaces Prisma/MongoDB
- APScheduler — in-process jobs replacing the Lambda/EventBridge crons
- Docker / Docker Compose for VM deployment

> This is a rewrite of the previous Node.js + AWS Lambda implementation
> (`handler.js`, `serverless.yml`, Prisma, `puppeter/`), which has been removed.
> The bot is now a single long-running container: outbound Telegram polling
> plus outbound BookMyShow API calls, nothing inbound.

## Commands

| Command | Description |
|---|---|
| `/start` | Show available commands (requires unlock when `BOT_PASSWORD` is set) |
| `/unlock <password>` | Unlock access when a password gate is configured (`BOT_PASSWORD` env). Everyone must unlock once per chat; existing enrollments keep alerting meanwhile |
| `/enroll <movie_code> <venue_code> <DD-MM-YYYY> [seats:N] [cat:NAME] [screen:TEXT] [time:HH:MM] [watch:unblock]` | Notify me when this movie is listed at this venue on this date. Date must be within 2 weeks. Optional `seats:N` = only alert when N adjacent seats are available; `cat:NAME` = only seats in that category; `screen:TEXT` = only shows on a matching screen (fuzzy match on screen name/type, e.g. `screen:PCX`, `screen:SCREEN 6`); `time:HH:MM` = only that showtime (e.g. `time:12:55`, `time:2:00PM`); enrollment keeps watching until all preferences are met; `watch:unblock` = also alert whenever previously blocked seats become available again after booking opens. Example: `/enroll ET00310790 PVKC 22-04-2021 seats:2 cat:GOLD screen:PCX time:20:30 watch:unblock` |
| `/track <venue_code> <DD-MM-YYYY> <movie name...> [flags]` (alias `/search`) | Watch a venue/date for a movie by (fuzzy) **name** — no event code needed, useful before BMS lists the film. Date must be within 2 weeks; the usual `seats:`/`cat:`/`screen:`/`time:`/`watch:unblock` flags apply and take effect once matched. Example: `/track PRHN 17-12-2026 Avengers Doomsday screen:PCX watch:unblock` |
| `/wl` | Show your waiting list, with the enrollment id (`#<id>`) of each entry |
| `/delete <id>` (alias `/cancel`) | Remove an enrollment by id, e.g. `/delete 4` |
| `/seats <movie_code> <venue_code> <DD-MM-YYYY> [HH:MM]` | Seat availability per showtime (available/total + per-category counts); with a time (e.g. `11:00`, `14:00`) sends a seat-layout **PNG photo** for that show (🟩 available · ⬛ booked · 🟧 unknown; rendered at 2× on the layout's fixed slot grid — aisles/spacer rows preserved — for crisp pinch-zoom), falling back to a text map if rendering fails |
| `/venue` | List available venue codes (Hyderabad) |

Movie codes are in the movie page URL, e.g.
`https://in.bookmyshow.com/kochi/movies/spider-man-no-way-home/ET00310790`.

## How it works

1. `/enroll` stores `(chat_id, movie_code, venue_code, date)` in SQLite.
2. Every `REMAINDER_INTERVAL_SECONDS` (default 120 s) the remainder job calls
   the BookMyShow v3 venue API
   (`/api/v3/mobile/showtimes/byvenue`) directly via `curl_cffi` for each
   enrollment and checks whether the movie code is listed.
3. On a match it sends a Telegram message and deletes the enrollment. The
   message is enriched from the same payload — movie title, language/dimension,
   venue name and showtimes — e.g.:

   ```
   🎬 Idupu Kayitham (ET00526528) — Telugu · 2D tickets are open!
   Prasads Multiplex: Hyderabad (PRHN) on 14 Dec 2026
   Showtimes:
   11:00 AM (SCREEN 2): 345 seats available
   🎟 https://in.bookmyshow.com/movies/hyderabad/seat-layout/ET00526528/PRHN/260233/20261214
   02:00 PM (SCREEN 2): 328 seats available
   🎟 https://in.bookmyshow.com/movies/hyderabad/seat-layout/ET00526528/PRHN/260234/20261214
   ```

   Each showtime links straight to its seat-selection page; `/seats` shows
   the same per-show links (and in the seat-map photo caption).

   Seat counts come from the `GETSEATLAYOUT` seat service
   (`services-in.bookmyshow.com/doTrans.aspx`), decrypted by
   `services/seat_decoder.py`; the same data backs the `/seats` command.
   Seat lookups are best-effort — failures degrade to time/screen only.

   `/wl` likewise enriches listed movies live (one schedule lookup per
   venue+date group) and falls back to bare codes for movies not yet listed.
   A daily 00:00 UTC job deletes expired enrollments.

4. **Unblock watcher** (`watch:unblock`): in Hyderabad, seats are often
   blocked at opening and released later. With `watch:unblock` the enrollment
   stays active after the opening alert; every `UNBLOCK_INTERVAL_SECONDS`
   (default 120s) the bot re-fetches each show's seat layout, diffs it
   against a compressed snapshot from the previous poll, and alerts only on
   seats that transitioned blocked → available (throttled per show by
   `UNBLOCK_ALERT_COOLDOWN_SECONDS`, default 600s). With `seats:N`/`cat:NAME`
   set, only newly freed seats satisfying the preference trigger an alert.

## Run on a VM (Docker)

```bash
git clone <this repo> && cd bookmyshow-bot

cp .env.example .env   # set TELEGRAM_BOT_TOKEN (from @BotFather)
docker compose up -d --build
docker compose logs -f bot
```

Data persists in the `bookmyshow-data` Docker volume (`/data/bookmyshow.db`).

Before first start: **stop the old setup** (`serverless remove`) — Telegram
allows only one consumer per bot; polling against a bot that still has the
Lambda webhook active fails with `409 Conflict`. Also rotate the bot token if
the old `env.js` token was ever committed (it was) via @BotFather → `/revoke`,
then update `.env`.

## Local development (uv)

```bash
uv sync --group dev
uv run pytest
uv run ruff check bms_notifier tests

cp .env.example .env   # set TELEGRAM_BOT_TOKEN + DATABASE_PATH=data/bookmyshow.db
uv run python -m bms_notifier
```

## Configuration (.env)

| Variable | Default | Description |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | — (required) | Bot token from @BotFather |
| `DATABASE_PATH` | `data/bookmyshow.db` (Docker: `/data/bookmyshow.db`) | SQLite file |
| `BMS_REGION_CODE` / `BMS_REGION_SLUG` | `HYD` / `hyderabad` | BookMyShow region |
| `BMS_IMPERSONATE` | `chrome` | `curl_cffi` fingerprint target |
| `BMS_IMPERSONATE_FALLBACKS` | `firefox,safari` | Targets tried in order when the primary is Cloudflare-challenged |
| `BMS_CHALLENGE_COOLDOWN_SECONDS` | `300` | Pause after all targets are challenged |
| `HEARTBEAT_PATH` | `/tmp/bookmyshow-bot-heartbeat` | Liveness file for the Docker healthcheck |
| `BMS_TIMEOUT_SECONDS` | `20` | BookMyShow request timeout |
| `REMAINDER_INTERVAL_SECONDS` | `120` | How often enrollments are checked |
| `REMAINDER_CONCURRENCY` | `5` | Parallel BookMyShow checks |
| `LOG_LEVEL` | `INFO` | Logging level |

## Project layout

```
bms_notifier/
  main.py               entrypoint: polling + scheduler lifecycle
  config.py             env-based settings
  venues.py             Hyderabad venue list for /venue
  db/repository.py      SQLite storage for enrollments
  services/
    bms_client.py       curl_cffi BookMyShow v3 client + response parsing
    notify.py           remainder + cleanup jobs
  telegram/handlers.py  /start /enroll /wl /venue
  scheduler.py          APScheduler wiring
tests/                  pytest suite (fixtures include a real BMS payload)
Dockerfile              python:3.12-slim + uv, non-root, /data volume
docker-compose.yml      single `bot` service
```

## Deliberate behaviour changes vs the Node version

- **Validation window:** `/enroll` accepts today … today+7 by calendar date
  (the old `moment().isBetween(now, now+7d)` rejected same-day dates because
  the parsed date is midnight, i.e. in the past).
- **Daily cleanup actually deletes:** rows with `date < today` are removed
  (the old job compared a `YYYY-MM-DD` string to a DateTime field).
- **Error text:** invalid-input replies say `/enroll` (the old text said `/reg`).
- **BookMyShow API:** v3 endpoint with `x-app-code: WEBV2` + region headers and
  `curl_cffi` impersonation, replacing v2 (`appCode=MOBAND2`) behind Puppeteer.
  Response parsing (`ShowDetails[0].Event[].ChildEvents[].EventCode`) is unchanged.
- **Database:** SQLite on a Docker volume instead of MongoDB Atlas.
  Pending enrollments from the old deployment are not carried over.
