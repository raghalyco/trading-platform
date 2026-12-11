# Kite Scanner Bot

A local trading-research web app on Kite Connect or free Yahoo Finance data: multiple daily
stock scanners (Stage 2, DarvaX, Martin Luk, AVWAP, Episodic Pivot and
more), sector analysis, backtests and optional Telegram alerts. Everything
runs locally on your machine; nothing is hosted or auto-traded.

---

## 1. Setup and running each scanner

Every scanner here can run on either of two market-data sources:

| Source | Needs | Good for | Not available |
|---|---|---|---|
| **Yahoo Finance** (`yahoo`) | Nothing: free, no account, no login | All daily scanners, backtests on daily bars, charts | Live option quotes, 5 sector indices (Pvt Bank, Media, Healthcare, Consumer Durables, Oil & Gas). Prices can lag a few minutes; 1-minute history only goes back ~30 days, 5/15-minute ~60 days. |
| **Kite Connect** (`kite`) | A paid Kite Connect API subscription (developers.kite.trade) and a manual login once per day | Everything, including live quotes and the F&O universe | |

You choose the source in `scanner/.env` (see step 4). If Kite is not
working (for example "Invalid api_key" because the API subscription has
lapsed), set `DATA_SOURCE=yahoo` and every scanner runs without any Kite
credentials.

All commands below are for **Windows PowerShell**, run from the
`trading-platform\scanner` folder. On macOS/Linux use `python3`,
`source .venv/bin/activate` and `/` paths instead.

### Step 1: Install Python

Python 3.10 or newer (3.13 is what this was tested on). Check with:

```powershell
python --version
```

### Step 2: Create a virtual environment (once)

```powershell
cd C:\Users\LENOVO\code\trading-platform\scanner
python -m venv .venv
```

Activate it in every new terminal before running anything:

```powershell
.\.venv\Scripts\Activate.ps1
```

If PowerShell refuses to run the script, allow it once for your user with
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, or skip activation
and call `.\.venv\Scripts\python.exe` directly instead of `python`.

### Step 3: Install the dependencies (once, and after pulling changes)

```powershell
python -m pip install -r requirements.txt
```

(`python app.py` also installs anything missing on startup through
`bootstrap.py`, but the standalone scripts do not, so run this once.)

### Step 4: Create `scanner\.env` and pick the data source

```powershell
Copy-Item .env.example .env
notepad .env
```

Set the data source:

```ini
# auto  = Kite if today's Kite login is cached and valid, else Yahoo Finance
# kite  = Kite only (asks for the daily login if needed, stops if Kite fails)
# yahoo = Yahoo Finance only (no Kite credentials needed)
DATA_SOURCE=yahoo
```

You can override it for one scanner only. Leave a line blank to follow
`DATA_SOURCE`:

| Variable | Applies to |
|---|---|
| `DATA_SOURCE_DASHBOARD` | `app.py` web dashboard (port 5000) |
| `DATA_SOURCE_BACKTEST` | `main.py`, `explain_signal.py` |
| `DATA_SOURCE_STAGE2` | `stage2_scanner.py`, `stage2_backtest.py`, `stage2_app.py` (port 5002), the Stage 2 charts |
| `DATA_SOURCE_LUK` | `luk_scanner.py` and the dashboard's Martin Luk tab |
| `DATA_SOURCE_AVWAP` | `avwap_scanner.py` and the dashboard's AVWAP Scanner tab |

Example: everything on Yahoo except the dashboard on Kite:

```ini
DATA_SOURCE=yahoo
DATA_SOURCE_DASHBOARD=kite
```

Order of precedence: the `--source` command-line flag (standalone
scripts) or `?source=` on a URL (web apps), then `DATA_SOURCE_<SCANNER>`,
then `DATA_SOURCE`, then `auto`. Every run prints the source it actually
used (for example `Data source: Yahoo Finance`), and the JSON/API results
carry a `source` field.

**Only for Kite:** also fill in your API credentials in the same file:

```ini
KITE_API_KEY=your_api_key_here
KITE_API_SECRET=your_api_secret_here
```

(The repo-root `trading-platform\.env` works too; the signal engine and
execution bot read that one.) With `DATA_SOURCE=yahoo` you can leave the
placeholders as they are.

### Step 5 (Kite only): log in once per day

Kite access tokens expire every night (around midnight IST), so before the
first Kite run of the day:

```powershell
python kite_auth.py
```

1. It prints a `https://kite.zerodha.com/connect/login?...` URL. Open it in
   your browser.
2. Log in with your Zerodha user ID, password and TOTP.
3. You are redirected to your app's redirect URL. The page may show an
   error, that's fine: copy the whole URL from the address bar (or just the
   `request_token=` value).
4. Paste it into the terminal and press Enter. It's single-use and expires
   in a couple of minutes, so paste it promptly.
5. It prints `Profile: <your name>` and caches the token in
   `trading-platform\cache\access_token.json` for the rest of the day.
   Every app in the repo reuses it.

(`python -m shared.kite_auth` from the `trading-platform` folder does the
same thing.) If this step fails with **"Invalid api_key"**, the API key is
wrong or the Kite Connect subscription has lapsed: renew it at
developers.kite.trade, or use `DATA_SOURCE=yahoo` meanwhile.

With `DATA_SOURCE=auto` the scanners never prompt for a login: they use
today's cached token if there is one, otherwise they print
`Kite not available ... falling back to Yahoo Finance` and carry on.
With `DATA_SOURCE=kite` they ask for the login themselves if needed.

### Step 6: Run a scanner

Each scanner runs on its own; you don't need to start the dashboard to use
the standalone ones. Universes for the standalone scanners are `nifty50`,
`nifty100`, `nifty200` and `nifty500` (constituent lists are downloaded
from NSE and cached for a day). Results are saved under `scanner\results\`
as JSON and CSV with a timestamp in the name.

#### a) Web dashboard (all tabs): `app.py`, port 5000

```powershell
python app.py
```

Open **http://127.0.0.1:5000**. The first start builds the universe and
warms the caches, which takes a few minutes on Yahoo; later starts are
quicker. The universe is `UNIVERSE_MODE` in `.env` (default `nifty500`;
`fno` only works on Kite or with a cached Kite F&O dump). The Stage 2,
**Martin Luk** and **AVWAP Scanner** tabs live in the same sidebar (the
last two show the pages also reachable directly at
**http://127.0.0.1:5000/luk** and **http://127.0.0.1:5000/avwap**).
Source: `DATA_SOURCE_DASHBOARD`, else `DATA_SOURCE` (the Luk and AVWAP tabs
follow `DATA_SOURCE_LUK` / `DATA_SOURCE_AVWAP`). Stop with Ctrl+C.
`run_scanner.bat` starts it minimised, logging to `..\logs\scanner.log`.

On Yahoo, option-strike suggestions have no option prices. Every tab works.

#### b) Stage 2 scanner (command line): `stage2_scanner.py`

```powershell
python stage2_scanner.py --universe nifty200 --source yahoo
```

Stage 2 filter plus the inside-bar/doji setup layer (Nifty 50 members are
excluded). Leave out `--source` to use `DATA_SOURCE_STAGE2`/`DATA_SOURCE`.
Shortcut: `run_stage2.bat` (extra arguments are passed through, e.g.
`run_stage2.bat --source kite`).

**Universes (Stage 2, Martin Luk, AVWAP).** All three take
`--universe nifty50|nifty100|nifty200|nifty500|fno` on the command line,
`?universe=...` on their APIs (`/api/stage2`, `/api/luk`, `/api/avwap`),
and have the same choices in their page's universe dropdown. `fno` is the
NSE F&O stock list (derivative-eligible equities only, no indices; 218
stocks in Dec 2026, 168 after Stage 2 drops the Nifty 50 members). It is
read from NSE's `fo_mktlots.csv`
(`https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv`), cached for
24 hours in `cache/fno_constituents.csv`. If NSE can't be reached, the
stale cache is used, and with no cache the static list
`data/fno_stocks.csv`. Refresh that static list whenever NSE changes the
F&O list (usually at the start of a month):

```powershell
python stage2_scanner.py --refresh-fno
```

This list does not need Kite, so `fno` works with both `yahoo` and `kite`
data (unlike the dashboard's own `UNIVERSE_MODE=fno`, which uses the Kite
NFO dump).

#### c) Stage 2 backtest: `stage2_backtest.py`

```powershell
python stage2_backtest.py --universe nifty200 --months 6 --source yahoo
```

Replays the Stage 2 setups over the last N months. Shortcut:
`run_stage2_backtest.bat`.

#### d) Stage 2 / AVWAP / Luk web app: `stage2_app.py`, port 5002

```powershell
python stage2_app.py
```

Open **http://127.0.0.1:5002** (Stage 2), **http://127.0.0.1:5002/avwap**
and **http://127.0.0.1:5002/luk**. Charts open at
`http://127.0.0.1:5002/s2chart/<SYMBOL>`. Use another port with
`$env:PORT=5003; python stage2_app.py`. To pick the source for one
request, add `source=yahoo` or `source=kite` to the API URL, e.g.
`http://127.0.0.1:5002/api/stage2?universe=nifty200&source=yahoo`.
Shortcut: `run_stage2_app.bat` (restarts anything on port 5002 and opens
the browser).

#### e) Martin Luk swing scanner: `luk_scanner.py`

```powershell
python luk_scanner.py --universe nifty500 --source yahoo
python luk_scanner.py --universe fno --source yahoo
```

Pullback / inside day / breakout / episodic-pivot setups on relative
strength leaders, with a Nifty-vs-50-EMA market filter. Source:
`DATA_SOURCE_LUK`. Shortcuts: `run_luk_scan.bat`, and
`schedule_luk_windows.bat` to register a daily Windows scheduled task.

#### f) AVWAP mini-coil scanner: `avwap_scanner.py`

```powershell
python avwap_scanner.py --universe nifty200 --source yahoo
python avwap_scanner.py --universe fno --source yahoo
```

Anchored-VWAP coil breakouts. Source: `DATA_SOURCE_AVWAP`. Shortcut:
`run_avwap_scan.bat`.

#### g) Main 6-month backtest: `main.py`

```powershell
python main.py
```

Runs the momentum-breakout backtest over the universe and writes the
report to `results\`. Source: `DATA_SOURCE_BACKTEST`.

#### h) Explain one signal: `explain_signal.py`

```powershell
python explain_signal.py RELIANCE 2026-11-20
python explain_signal.py RELIANCE 2026-11-20 --ema10
```

Shows every rule pass/fail with the real numbers for one stock on one
date. Source: `DATA_SOURCE_BACKTEST`.

#### i) Signal engine (separate app, port 8000)

The NIFTY/SENSEX signal dashboard in `..\signal_engine` has its own
selector, `DATA_SOURCE=auto|kite|yahoo|simulator` in
`signal_engine\.env`. See [signal_engine/README.md](../signal_engine/README.md);
in short:

```powershell
cd ..\signal_engine
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m app.api.main
```

then open **http://localhost:8000**.

### Troubleshooting

- **"Invalid api_key"** at the Kite login: the key is wrong or the Kite
  Connect subscription has lapsed. Use `DATA_SOURCE=yahoo` until it's
  renewed.
- **"Cached Zerodha access token is stale"**: today's login hasn't been
  done yet. Run `python kite_auth.py` (step 5), or ignore it on `auto`
  (it falls back to Yahoo).
- **Yahoo returns few or no rows**: Yahoo occasionally rate-limits; wait a
  minute and re-run. Cached data lives in `cache\yf_*.parquet` (Yahoo)
  and `cache\daily_*.parquet` (Kite), so a re-run is fast.
- **`ModuleNotFoundError`**: the venv isn't active, or step 3 was skipped.

---

## 2. The Web Dashboard (port 5000)

Sidebar order (top to bottom):

**Market Overview**
- **Sector Analysis** *(default landing tab)*: ranks NSE sector indices by
  1-day / 5-day / 1-month momentum and flags 20-day sector breakouts.
  `sector_scanner.py` / `/api/scan_sector`.
- **Trending Stocks by Sector**: one card per sector with its top movers
  today, from NSE's per-sector constituent lists (`sector_constituents.py`,
  `trending_scanner.py` / `/api/scan_trending`). If a card is empty, look
  for a `[warn] couldn't fetch constituents...` line and fix the URL in
  `config.SECTOR_CONSTITUENT_URLS`.
- **Sector Breakouts (Custom)**: your own theme baskets from
  `config.CUSTOM_SECTOR_BASKETS` (`custom_baskets.py` / `/api/custom_baskets`).
- **Breakout Radar**: RS quadrant, PDH/PDL breach, multi-timeframe ORB and
  money flow (`breakout_radar.py` / `/api/scan_breakout_radar`).

**Strategy Screeners**
- **Stock for day** + **Backtest (3M)**: Smart Money BUY/SELL list
  (`smart_money_pipeline.py`, `smart_money_backtest.py`).
- **Stage 2**: Stage 2 filter + inside-bar/doji setup (`stage2_scanner.py`
  / `/api/stage2`).
- **DarvaX (Darvas Box)** + **Backtest (6M)** (`darvax.py`,
  `darvax_backtest*.py`). A confirmed breakout on the latest bar
  (`status=BREAKOUT`, fresh data, volume gate passed) sends one Telegram
  alert per stock directly from `scan_darvax` (`config.DARVAX_SEND_TELEGRAM`,
  deduped per stock/day, market-hours only) — so it fires from the dashboard
  and from the scheduled scan too: `python scheduled_scan.py --only darvax`.
  DarvaX is alert-only there (no daily summary), and a darvax-only scheduled
  run is exempt from `TELEGRAM_PAUSE_OTHER_PAGES` like the dashboard alerts.
- **Martin Luk**: the Luk swing scanner page (`luk_scanner.py`, served at
  `/luk` with data from `/api/luk`, both in `stage2_chart.py`).
- **AVWAP Scanner**: the anchored-VWAP mini-coil scanner page
  (`avwap_scanner.py`, `/avwap` + `/api/avwap` in `stage2_chart.py`).

**Episodic Pivot**
- **Episodic Pivot (Delayed EP)** + **Backtest (6M)** (`episodic_pivot.py`,
  `ep_backtest*.py`).

**My Trading**
- **My Trades**: the journal behind every "☆ Track" button
  (`trade_tracker.py` / `/api/tracked`).

Charts: Stock for day and the scan helpers open `/support-chart/<SYMBOL>`
(geometry from `support_bounce.py`), DarvaX opens `/darvax-chart/<SYMBOL>`,
and Stage 2 / Luk / AVWAP open `/s2chart/<SYMBOL>`, all drawn with Vela.

**Shared dashboard behavior:** every table column is click-to-sort, and
each tab loads its data the first time you open it.

---

## 3. Backtest details (`main.py` command-line backtest)

- **Window is always rolling**, never a fixed date range —
  `config.refresh_backtest_window()` recomputes "today minus
  `BACKTEST_MONTHS` (default 6) to today" at the start of every single
  backtest run, so it never goes stale even if the server's been running
  for weeks.
- **Entry**: next trading day's open after the signal day.
- **Exit target**: 15% (`TARGET_MAX_PCT`); `TARGET_MIN_PCT=10` is tracked
  as a `hit_min_target` flag on every trade so you can filter either way.
- **Time stop**: 60 trading days (`MAX_HOLDING_DAYS`) if target never hit.
- **No stop-loss** by default (the original screen didn't define one) —
  set `STOP_LOSS_PCT` in `config.py` to add one.
- **One open position per symbol at a time** — a new signal while a trade
  is still open is skipped (matches how you'd actually trade alerts).
- **Market cap**: Kite has no fundamentals endpoint. Put a CSV at
  `data/market_cap.csv` (columns `symbol,market_cap_cr`) — falls back to a
  slow, parallelized `yfinance` lookup if you skip this.
- **Known bias to keep in mind**: the universe (Nifty 500 by default) is
  *today's* constituents, not what it looked like on each historical date
  — this can inflate the backtest's win rate somewhat (survivorship bias),
  and isn't really fixable without a paid historical-constituent dataset.

**Verifying the numbers yourself:** `python verify_backtest.py
results/trades_<timestamp>.csv` independently recomputes win rate from
scratch (not reusing `backtest.py`'s own math) and flags real logic bugs —
impossible date ordering, overlapping trades, mismatched flags. For a
single symbol/date, `python explain_signal.py SYMBOL YYYY-MM-DD --ema10`
prints every one of the 13 rules with the actual numbers, pass/fail, for
that specific day.

---

## Smart Money pipeline (sector leaders → structure/momentum signal)

End-to-end flow matching the trading requirement:

1. Rank sector indices → take top `SMART_MONEY_TOP_SECTORS` (default 5,
   optionally require above EMA20).
2. Take top `SMART_MONEY_STOCKS_PER_SECTOR` stocks from each of those
   sectors (today / 1D momentum).
3. On each leader, evaluate the Smart Money / Pine-style gates on closed
   5m candles: multi-TF EMA20+VWAP trend, CHoCH/BOS structure, momentum,
   volume, N-bar breakout.
4. When all gates pass → BUY/SELL with ATR-based entry / SL / target / R:R
   / confidence.
5. Telegram alert via `format_smart_money_alert`.

```bash
python test_smart_money_strategy.py   # offline unit tests
```

API: `GET/POST /api/smart_money/scan` (add `?telegram=0` to skip Telegram).
Tunables live under the `SMART_MONEY_*` block in `config.py`.

---

## 4. File map

| File | What it does |
|---|---|
| `app.py` | Flask web app (port 5000) — every dashboard tab |
| `bootstrap.py` | Single-entry-point setup (deps, `.env`, folders) |
| `config.py` | All tunable settings — thresholds, universe, backtest window, Telegram |
| `kite_auth.py` | Manual Kite login flow (no stored credentials) |
| `kite_client.py` | Historical/live data fetching, disk caching, rate limiting |
| `universe.py` | Builds the stock universe (Nifty 500 / all NSE / custom file) |
| `indicators.py` | EMA, SMA, RSI, ADX, rolling-max (shared by all scanners) |
| `scanner.py` | Momentum Breakout (13-condition) scanner |
| `ema10_scanner.py` | EMA10 Pullback scanner |
| `nday_scanner.py` | N-Day Breakout (near N-day high/low) scanner |
| `sector_scanner.py` | Sector Analysis (index-level momentum/breakout) |
| `sector_constituents.py` | Fetches per-sector stock lists from NSE |
| `trending_scanner.py` | Trending Stocks by Sector |
| `live_scan.py` | Wraps all scanners for "run against today's data" |
| `backtest.py` | Trade simulation + rolling-window backtest engine |
| `report.py` | Standalone HTML report generator (for `main.py`'s CLI output) |
| `smart_money_strategy.py` | Pine-style multi-TF / CHoCH-BOS / momentum / volume / breakout gates |
| `smart_money_pipeline.py` | Top sectors → leaders → strategy → signals |
| `support_bounce.py` | Support / chart-pattern geometry for `/support-chart/<SYMBOL>` |
| `stage2_scanner.py`, `stage2_chart.py` | Stage 2 scan; chart, Luk and AVWAP routes (blueprint shared by `app.py` and `stage2_app.py`) |
| `luk_scanner.py`, `luk.html` | Martin Luk scanner and its page |
| `avwap_scanner.py`, `avwap.html` | AVWAP mini-coil scanner and its page |
| `telegram_alerts.py` | Telegram bot messaging (Smart Money / Episodic Pivot formats) |
| `main.py` | Standalone CLI backtest runner (alternative to the web app) |
| `explain_signal.py` | Shows exactly why a symbol did/didn't signal on a given date |
| `verify_backtest.py` | Independently re-verifies backtest summary stats |
| `debug_yfinance.py` | Diagnostic for yfinance market-cap lookup issues |
| `test_with_synthetic_data.py` | Scanner/backtest sanity check, no Kite needed |
| `test_smart_money_strategy.py` | Smart Money strategy unit tests, no Kite needed |
| `templates/index.html` | The dashboard UI (every tab, single file) |

---

## 5. Roadmap / not yet built

- **Auto-trading**: deliberately not built. When ready, the plan (per
  earlier discussion) is to have this write signals into your *existing*
  Telegram-to-Zerodha bot's file-based `SIGNAL_SOURCE`, reusing its
  already-tested execution/risk logic rather than duplicating
  order-placement code here.
- **WhatsApp alerts**: Telegram was chosen over WhatsApp since WhatsApp
  has no free API for individuals (Meta Business API needs verification,
  Twilio is paid/sandboxed). Not built.
- Sector-constituent URL verification (see caveat in Section 2).

## 6. Access from the internet (Cloudflare Tunnel)

This puts the dashboard (port 5000) and the signal engine (port 8000) on a
web address you can open from your phone or any browser, while both apps
keep running on this PC. Cloudflare Tunnel makes an outgoing connection from
the PC to Cloudflare, so you don't open any router ports. Cloudflare Access
puts an email login in front, so only you can get in.

> **Neither app has a login unless you set `APP_PASSWORD` (step 4, alternative).** Anyone who reaches the URL can run
> scans, send Telegram alerts, and edit or purge the trade journal. Always
> put Cloudflare Access in front (step 4), and keep the quick test URL in
> step 2 running only for a few minutes.

**It only works while this PC is on**, awake, online, and running both apps
plus cloudflared. If the PC sleeps or shuts down, the URL shows a
Cloudflare error page until it's back. To stop sleep: Settings > System >
Power & battery > Screen and sleep > "When plugged in, put my device to
sleep after" = **Never**.

### Step 1: Install cloudflared

In PowerShell:

```powershell
winget install --id Cloudflare.cloudflared
```

Close and reopen PowerShell, then check it with `cloudflared --version`.
(Without winget: download `cloudflared-windows-amd64.msi` from the
cloudflared GitHub releases page and run it.)

Start both apps first with `..\start_apps.bat` (from the repo root), and
check that http://localhost:5000 and http://localhost:8000 open on this PC.
`start_apps.bat` turns Flask debug mode off; see "Safety notes" below.

### Step 2 (optional): quick test URL, no account needed

```powershell
cloudflared tunnel --url http://localhost:5000
```

After a few seconds it prints a random `https://<words>.trycloudflare.com`
address. Open it on your phone. Press **Ctrl+C** to stop it. Use a second
PowerShell window with `--url http://localhost:8000` to test the signal
engine.

This URL has **no login** and changes every run. Use it only to check that
the tunnel works, then stop it.

### Step 3: Named tunnel on your own domain

You need a free Cloudflare account and a domain whose DNS is on Cloudflare
(Cloudflare dashboard > **Add a domain**, then change the nameservers at
your registrar to the two Cloudflare gives you; wait until it says Active).
Below, `example.com` stands for your domain.

1. In the Cloudflare dashboard, open **Zero Trust** (first time: pick a team
   name and the **Free** plan), then **Networks > Tunnels** and choose
   **Create a tunnel** > **Cloudflared**. Name it `trading-pc`.
2. Pick **Windows**. The page shows a command like
   `cloudflared.exe service install eyJh...`. Open **PowerShell as
   Administrator** and run that command exactly as shown. This **installs
   cloudflared as a Windows service** that starts with Windows, so you don't
   need to keep a window open. Wait until the page shows the connector as
   **Connected**, then click **Next**.
3. Add two public hostnames (the tab may be called **Public Hostname** or
   **Routes > Published application**):

   | Subdomain | Domain | Service type | URL |
   |-----------|--------|--------------|-----|
   | `scanner` | `example.com` | HTTP | `localhost:5000` |
   | `signals` | `example.com` | HTTP | `localhost:8000` |

   Save. Cloudflare creates the DNS records for you.

Don't open the URLs yet. Set up step 4 first, because until then they
have no login.

The token in that install command is a password for your tunnel. Don't
share it or put it in a file in this repo.

### Step 4: Cloudflare Access email login

1. **Zero Trust > Settings > Authentication** (or **Integrations > Identity
   providers**): check that **One-time PIN** is listed; add it if not.
2. **Zero Trust > Access > Applications > Add an application > Self-hosted.**
   - Name: `Trading platform`
   - Session duration: `24 hours` (or what you prefer)
   - Add both public hostnames: `scanner.example.com` and
     `signals.example.com`.
   - Identity provider: **One-time PIN**.
3. Add a policy: name `Only me`, action **Allow**, rule **Include > Emails**
   = your own email address (add more emails only for people you trust).
   Save the application.
4. Open `https://scanner.example.com` in a private window. You should see a
   Cloudflare login page. Enter your email, then type the code Cloudflare
   emails you. Check `https://signals.example.com` the same way.

The signal engine's phone re-login page is then at
`https://signals.example.com/admin/<SIGNAL_ENGINE_ADMIN_TOKEN>/login`, behind
the same email login.

### Step 4 (alternative, no card needed): app password + CLI tunnel

If you skip Zero Trust (it asks for a card even on the free plan), use a
password built into the apps and a tunnel made from the command line.
Domains on Cloudflare don't need Zero Trust for this.

1. **Set a password.** Add these lines to **both** `scanner\.env` and
   `signal_engine\.env` (pick your own long password, don't reuse one):

   ```
   APP_USERNAME=admin
   APP_PASSWORD=<a long random password>
   ```

   Restart the apps. The browser now asks for the username and password
   (HTTP Basic login) on every page and API call. When `APP_PASSWORD` is
   empty or missing there's no login, so check it works (a private window
   should ask for the password) **before** you create the tunnel.
   Use it only over `https://` (the tunnel is https).
2. **Log in once** (opens your browser; pick `lycogent.com`):

   ```powershell
   cloudflared tunnel login
   ```
3. **Create the tunnel and DNS names:**

   ```powershell
   cloudflared tunnel create trading-pc
   cloudflared tunnel route dns trading-pc scanner.lycogent.com
   cloudflared tunnel route dns trading-pc signals.lycogent.com
   ```
4. **Config file** `%USERPROFILE%\.cloudflared\config.yml` (use the tunnel id
   and credentials file name that `create` printed):

   ```yaml
   tunnel: <TUNNEL-ID>
   credentials-file: C:\Users\LENOVO\.cloudflared\<TUNNEL-ID>.json
   ingress:
     - hostname: scanner.lycogent.com
       service: http://localhost:5000
     - hostname: signals.lycogent.com
       service: http://localhost:8000
     - service: http_status:404
   ```
5. **Run it:** `cloudflared tunnel run trading-pc`, or as an always-on
   service from an Administrator PowerShell: `cloudflared service install`.

The password is weaker than Cloudflare Access (no lockout, no email code),
so make it long, and take the tunnel down (Ctrl+C or
`cloudflared service uninstall`) when you don't need it.

### Step 5: Day-to-day

- The cloudflared service starts by itself with Windows. Check it in
  `services.msc` (service **Cloudflared agent**) or in the Tunnels page,
  which shows **Healthy** when connected.
- Start the apps each day with `start_apps.bat` and stop them with
  `stop_apps.bat`. If the apps are stopped but the tunnel is up, the URLs
  show a Cloudflare "502 Bad Gateway" page. That's expected.
- To take the site offline completely: in PowerShell as Administrator,
  `cloudflared service uninstall`, or delete the tunnel in the dashboard.
- Optional: `stage2_app.py` (port 5002) binds to 127.0.0.1 only. Add a
  third hostname to `localhost:5002` and to the Access application if you
  want it online too.

### Safety notes (checked before writing this section)

- **Flask debug mode.** `app.py` turns debug mode on unless
  `FLASK_DEBUG=0`. The Werkzeug debugger can run Python code from the
  browser, so it must never be reachable from the internet.
  `start_apps.bat` now sets `FLASK_DEBUG=0`. If you start `python app.py`
  by hand while the tunnel is running, set it first:
  `$env:FLASK_DEBUG=0; python app.py`.
- **No app login.** Both apps rely only on Cloudflare Access. Don't add a
  hostname for them without adding it to the Access application too.
- **Secrets are not served.** Flask only serves `scanner/static/`
  (`velakit.js`) and the templates. FastAPI only serves
  `signal_engine/app/frontend/`. Neither serves `.env`,
  `cache/access_token.json` or the journal database. No page has a hardcoded
  `localhost` URL, so everything works through the tunnel unchanged.
- **LAN exposure.** Both apps listen on `0.0.0.0` (on purpose, for
  Tailscale). That means anyone on the same Wi-Fi can open them without
  logging in. The tunnel doesn't need this: if you don't use Tailscale any
  more, set `SCANNER_HOST=127.0.0.1` and `SIGNAL_ENGINE_HOST=127.0.0.1`
  (for example at the top of `start_apps.bat`).
- **Orders.** The signal engine's "live" entries and `AUTO_TRADE` only write
  paper trades to the journal. They don't place Zerodha orders. If you
  ever wire in `kite.place_order`, review this section again first.

---

## Data sources

See [section 1](#1-setup-and-running-each-scanner): `DATA_SOURCE` / `DATA_SOURCE_<SCANNER>` in `scanner/.env`, implemented in `data_source.py` (`yahoo_client.py` and `kite_client.py` expose the same methods, so the scanners don't care which one they get).
