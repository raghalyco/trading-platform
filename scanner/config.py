"""
Central configuration. Tune everything here — nothing else in the codebase
should hardcode a threshold.
"""
import os
from datetime import date
from dateutil.relativedelta import relativedelta

# ---------------------------------------------------------------------------
# Kite Connect credentials (put real values in a local .env, never commit it)
# ---------------------------------------------------------------------------
KITE_API_KEY = os.environ.get("KITE_API_KEY", "")
KITE_API_SECRET = os.environ.get("KITE_API_SECRET", "")

# ---------------------------------------------------------------------------
# Backtest window — ALWAYS the latest N months ending today, recomputed
# fresh every time refresh_backtest_window() is called (backtest.py's
# run_backtest() does this automatically at the start of every run). Never
# hardcode dates here — a fixed range goes stale the moment "today" moves
# past it.
# ---------------------------------------------------------------------------
BACKTEST_MONTHS = 6


def refresh_backtest_window():
    global BACKTEST_START, BACKTEST_END
    BACKTEST_END = date.today()
    BACKTEST_START = BACKTEST_END - relativedelta(months=BACKTEST_MONTHS)
    return BACKTEST_START, BACKTEST_END


BACKTEST_START, BACKTEST_END = None, None
refresh_backtest_window()

# Extra daily history fetched BEFORE BACKTEST_START purely so EMA200 / weekly
# EMA20 / RSI / ADX have warmed up and aren't distorted at the start of the
# test window. 3 years is comfortably enough for daily EMA200 and weekly EMA20.
WARMUP_YEARS = 3

# ---------------------------------------------------------------------------
# Universe
# ---------------------------------------------------------------------------
# "all" = every NSE cash-segment equity from the Kite instrument dump.
# For a first dry run you may want to cap this — scanning ~2000 symbols x
# ~4 years of daily candles through Kite's historical API (rate-limited to
# ~3 req/sec) takes hours. Set MAX_UNIVERSE_SIZE to e.g. 300 to test quickly.
UNIVERSE_MODE = os.environ.get("UNIVERSE_MODE", "nifty500")     # "nifty50" | "nifty100" | "nifty200" | "nifty500" | "fno" | "all" | "file"
UNIVERSE_FILE = "data/universe.csv"   # used if UNIVERSE_MODE == "file", one symbol per line
MAX_UNIVERSE_SIZE = None       # e.g. 300 for a quick test run, None = no cap

# Market cap filter (Kite has no fundamentals endpoint — see README).
MARKET_CAP_CSV = "data/market_cap.csv"   # columns: symbol,market_cap_cr
MIN_MARKET_CAP_CR = 2000
USE_YFINANCE_FALLBACK = True   # slow, best-effort, only used if CSV missing/incomplete

# ---------------------------------------------------------------------------
# Scanner thresholds (mirrors the Chartink screen exactly)
# ---------------------------------------------------------------------------
EMA_FAST = 20
EMA_MID = 50
EMA_SLOW = 200
WEEKLY_EMA = 20
BREAKOUT_LOOKBACK = 20          # Max(20, Daily High), 1 day ago
VOLUME_SMA_PERIOD = 20
VOLUME_MULTIPLIER = 2.5
CLOSE_NEAR_HIGH_PCT = 0.98      # Close >= 0.98 * High
RSI_PERIOD = 14
RSI_MIN = 60
RSI_MAX = 75
ADX_PERIOD = 14
ADX_MIN = 25
EXTENSION_CAP = 1.15            # Close < 1.15 * EMA20 (not too extended)
WEEKLY_RSI_MIN = 50

# ---------------------------------------------------------------------------
# Second scanner: "EMA10 Pullback" — Close > EMA(10) but not extended more
# than EMA10_MAX_DISTANCE_PCT above it (still close to the line, not already
# run away from it).
# ---------------------------------------------------------------------------
EMA10_PERIOD = 10
EMA10_MAX_DISTANCE_PCT = 4.0

# ---------------------------------------------------------------------------
# Third scanner: "N-Day BO" (breakout proximity) — mirrors TradeBrahma's
# Swing Spectrum: stocks trading within NDAY_PROXIMITY_PCT of their N-day
# high (bullish / "near high") or N-day low (bearish / "near low"), for
# each lookback in NDAY_LOOKBACKS.
# ---------------------------------------------------------------------------
NDAY_LOOKBACKS = [10, 50]
NDAY_PROXIMITY_PCT = 1.0

# ---------------------------------------------------------------------------
# Fourth scanner: Sector Analysis — ranks NSE sector indices by momentum and
# flags sector-level breakouts. Names are matched case-insensitively/
# substring against Kite's INDICES instrument dump (see kite_client.py),
# since exact Kite tradingsymbol formatting for indices can vary slightly
# and isn't worth hardcoding blind.
# ---------------------------------------------------------------------------
SECTOR_INDEX_NAMES = [
    "NIFTY AUTO", "NIFTY BANK", "NIFTY FMCG", "NIFTY IT", "NIFTY METAL",
    "NIFTY PHARMA", "NIFTY PSU BANK", "NIFTY PVT BANK", "NIFTY REALTY",
    "NIFTY FIN SERVICE", "NIFTY MEDIA", "NIFTY ENERGY", "NIFTY HEALTHCARE",
    "NIFTY CONSUMER DURABLES", "NIFTY OIL AND GAS",
]
SECTOR_EMA_PERIOD = 20
SECTOR_BREAKOUT_LOOKBACK = 20  # days, for "sector breakout" flag

# ---------------------------------------------------------------------------
# Trending Stocks by Sector — per-sector constituent lists (NSE's free
# archives, same pattern as the Nifty 500 list). URLs follow NSE's standard
# naming convention but a few of the less common sectors' exact filenames
# aren't 100% certain without live verification — sector_constituents.py
# fails gracefully (skips + warns) per sector rather than crashing if one
# doesn't resolve.
# ---------------------------------------------------------------------------
SECTOR_CONSTITUENT_URLS = {
    "NIFTY AUTO": "https://archives.nseindia.com/content/indices/ind_niftyautolist.csv",
    "NIFTY BANK": "https://archives.nseindia.com/content/indices/ind_niftybanklist.csv",
    "NIFTY FMCG": "https://archives.nseindia.com/content/indices/ind_niftyfmcglist.csv",
    "NIFTY IT": "https://archives.nseindia.com/content/indices/ind_niftyitlist.csv",
    "NIFTY METAL": "https://archives.nseindia.com/content/indices/ind_niftymetallist.csv",
    "NIFTY PHARMA": "https://archives.nseindia.com/content/indices/ind_niftypharmalist.csv",
    "NIFTY PSU BANK": "https://archives.nseindia.com/content/indices/ind_niftypsubanklist.csv",
    "NIFTY PVT BANK": "https://archives.nseindia.com/content/indices/ind_nifty_privatebanklist.csv",
    "NIFTY REALTY": "https://archives.nseindia.com/content/indices/ind_niftyrealtylist.csv",
    "NIFTY FIN SERVICE": "https://archives.nseindia.com/content/indices/ind_niftyfinancelist.csv",
    "NIFTY MEDIA": "https://archives.nseindia.com/content/indices/ind_niftymedialist.csv",
    "NIFTY ENERGY": "https://archives.nseindia.com/content/indices/ind_niftyenergylist.csv",
    "NIFTY HEALTHCARE": "https://archives.nseindia.com/content/indices/ind_niftyhealthcarelist.csv",
    "NIFTY CONSUMER DURABLES": "https://archives.nseindia.com/content/indices/ind_niftyconsumerdurableslist.csv",
    "NIFTY OIL AND GAS": "https://archives.nseindia.com/content/indices/ind_niftyoilgaslist.csv",
}
TRENDING_STOCKS_PER_SECTOR = 6
TRENDING_LOOKBACK_DAYS = 60  # enough history for 1D % change (+ optional 5D field)
TRENDING_SEND_TELEGRAM = True
TRENDING_ALERT_INTERVAL_MINUTES = 15  # server-side background recheck cadence, market hours only

# ---------------------------------------------------------------------------
# Custom Sector/Theme Baskets — hand-curated micro-theme stock groups, for
# themes with no official tradeable NSE index (e.g. "AI IT Services",
# "Plastic Pipes & Packaging"). Unlike SECTOR_INDEX_NAMES above (real Kite
# index instruments), these have no official instrument to price - a
# synthetic basket value is computed instead (see custom_baskets.py: equal-
# weighted average of member stocks' closes - an approximation, not an
# official index methodology). Seed set seen from a reference Telegram bot;
# add/edit freely - "type" is just a display label (Custom/Thematic/Sectorial).
CUSTOM_SECTOR_BASKETS = {
    "Digital / AI IT Services": {
        "type": "Custom",
        "symbols": ["NETWEB", "AFFLE", "HAPPSTMNDS", "LTTS", "ZENSARTECH", "PERSISTENT"],
    },
    "Digital / AI IT Services - Extended": {
        "type": "Custom",
        "symbols": ["NETWEB", "AFFLE", "HAPPSTMNDS", "LTTS", "RATEGAIN", "ZENSARTECH"],
    },
    "Financial Market Infrastructure": {
        "type": "Custom",
        "symbols": ["KFINTECH", "IEX", "CAMS", "MCX", "BSE", "CDSL"],
    },
    "Plastic Pipes & Packaging": {
        "type": "Custom",
        "symbols": ["NILKAMAL", "TIMETECHNO", "APOLLOPIPE", "VIPIND", "PRINCEPIPE", "ASTRAL"],
    },
    # Official NSE index - pulled dynamically from sector_constituents.py's
    # real, current NIFTY MEDIA list rather than a hand-copied static list
    # (more accurate, self-updating). Already tracked in Sector Analysis
    # too via the real tradeable index instrument; this entry is just to
    # surface it in this same unified "custom baskets" view.
    "Nifty Media": {
        "type": "Sectorial",
        "source_sector": "NIFTY MEDIA",
    },
    # NOT verified against the original reference bot's exact list (its
    # member stocks were cut off in the screenshot) - this is my own
    # best-effort construction of real NSE-listed data-center/digital-
    # infrastructure names. Edit freely if you have the actual list.
    "Data Center & Digital Infra": {
        "type": "Custom",
        "symbols": ["TATACOMM", "STLTECH", "HFCL", "RAILTEL", "NETWEB", "SIFY"],
    },
}
CUSTOM_BASKET_EMA_PERIOD = 20
CUSTOM_BASKET_BREAKOUT_LOOKBACK = 20  # days, for basket breakout flag - same as SECTOR_BREAKOUT_LOOKBACK
CUSTOM_BASKET_SEND_TELEGRAM = True

# ---------------------------------------------------------------------------
# Telegram alerts
# ---------------------------------------------------------------------------
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
# PAUSE SWITCH: True = every Telegram alert from the OTHER pages (Trending,
# Custom Baskets, Smart Money, Episodic Pivot, Wick Sequence Breakout, and
# the weekday 2:30 PM Luk/AVWAP/Stage 2 scheduled scan) is skipped. Only the
# Breakout Radar alert (BREAKOUT_RADAR_SEND_TELEGRAM) still sends. Set to
# False and restart the app to resume everything.
TELEGRAM_PAUSE_OTHER_PAGES = True

# ---------------------------------------------------------------------------
# Scan window (2026-12-10). The apps stay reachable all the time, but every
# scan (background loops, 5-min Radar rescan + Telegram alerts, startup
# warm-up, page auto-refresh, scheduled_scan.py, the Luk task) only runs
# Mon-Fri between SCAN_RESUME_AT and SCAN_PAUSE_AFTER, India time (HH:MM).
# Outside it pages keep showing the last results with "Scans paused until
# 9:15 AM". See market_hours.py.
# ---------------------------------------------------------------------------
SCAN_RESUME_AT = "09:15"
SCAN_PAUSE_AFTER = "15:30"
# Let the Run Scan buttons still fetch fresh data while scans are paused.
SCAN_ALLOW_MANUAL_WHEN_PAUSED = False

# Pattern pages (Darvas, Episodic Pivot, WSB, Stock for day, Stage 2, Luk,
# AVWAP) list their stocks at once from the last saved scan; a background
# loop rescans each saved pattern/universe when it is older than this many
# minutes, inside the scan window only. 0 turns the loop off.
PATTERN_AUTO_REFRESH_MINUTES = int(os.getenv("PATTERN_AUTO_REFRESH_MINUTES", "15"))

# ---------------------------------------------------------------------------
# Smart Money pipeline — top trending sectors → sector leaders → Pine-style
# multi-TF / structure / momentum / volume / breakout signal → Telegram
# ---------------------------------------------------------------------------
SMART_MONEY_TOP_SECTORS = 5              # how many sector indices by today's (1D) momentum
SMART_MONEY_REQUIRE_SECTOR_ABOVE_EMA = True  # only sectors above their EMA20
SMART_MONEY_STOCKS_PER_SECTOR = 6        # top stocks by today's (1D) momentum per sector
SMART_MONEY_SIGNAL_INTERVAL = "5minute"  # chart TF for entries / structure
SMART_MONEY_HISTORY_DAYS = 10            # days of intraday history to fetch
SMART_MONEY_PIVOT_LENGTH = 5
SMART_MONEY_MOMENTUM_THRESHOLD_PCT = 0.01  # base % bar change (ATR-scaled)
SMART_MONEY_MIN_SIGNAL_DISTANCE = 5       # bars between signals (same symbol)
SMART_MONEY_VOLUME_LONG = 50
SMART_MONEY_VOLUME_SHORT = 5
SMART_MONEY_BREAKOUT_PERIOD = 5
SMART_MONEY_PRE_MOMENTUM_FACTOR = 0.5     # Pine pre_momentum_factor_base for READY
SMART_MONEY_STRUCTURE_LOOKBACK = 3        # CHoCH/BOS lookback for structure labels
SMART_MONEY_REQUIRE_STRUCTURE = False     # Pine: BUY/SELL gates do not require CHoCH/BOS
SMART_MONEY_SHOW_GET_READY = True         # surface READY when near full signal (Pine get_ready)
SMART_MONEY_HTF_INTERVAL = "15minute"     # higher-TF trend filter
SMART_MONEY_LTF_INTERVAL = "5minute"      # lower-TF alignment filter
SMART_MONEY_SL_ATR_MULT = 1.5             # stop distance = ATR(14) * mult
SMART_MONEY_TP_ATR_MULT = 3.0             # target distance = ATR(14) * mult
SMART_MONEY_SCAN_INTERVAL_SEC = 300       # CLI loop delay between full scans
SMART_MONEY_SEND_TELEGRAM = True

# Stock for day — Smart Money BUY/SELL screen on a focused index list
STOCK_FOR_DAY_UNIVERSE = "nifty100"       # "nifty50" | "nifty100" | "nifty200" | "nifty500"
STOCK_FOR_DAY_LOOKBACK_DAYS = 400         # daily history (patterns need multi-month swings)
STOCK_FOR_DAY_SEND_TELEGRAM = False       # list in UI by default; opt-in alerts
STOCK_FOR_DAY_BACKTEST_MONTHS = 3         # success-rate window for Stock for day backtest
STOCK_FOR_DAY_INCLUDE_SELL = True         # show Pine-style SELL labels alongside BUY

# Previous Support Bounce — trendlines, bottoms, wedges, triangles, flags, cup&handle
SUPPORT_BOUNCE_LOOKBACK_DAYS = 400        # need multi-month swing history (chart-style)
SUPPORT_BOUNCE_PIVOT_LENGTH = 5           # short swing pivot
SUPPORT_BOUNCE_MAJOR_PIVOT_LENGTH = 12    # major swing lows for trendlines
SUPPORT_BOUNCE_TOUCH_PCT = 2.0            # % band around support / trendline
SUPPORT_BOUNCE_ATR_TOUCH_MULT = 0.6       # also allow ATR-scaled touch band
SUPPORT_BOUNCE_MAX_DIST_PCT = 4.0         # max distance above support if only touching
SUPPORT_BOUNCE_MAX_BOUNCE_DIST_PCT = 7.0  # after a bounce, allow only a little extension
                                            # (was 12.0 — too generous, let already-moved
                                            # stocks through; tightened to keep results
                                            # near the support/buy zone, not post-move)
SUPPORT_BOUNCE_BOUNCE_BARS = 35           # lookback for probe + bounce (~5-7 weeks)
SUPPORT_BOUNCE_MIN_TRENDLINE_SEP = 25     # min bars between trendline anchors
SUPPORT_BOUNCE_MAX_PIVOTS_FOR_LINE = 10   # recent swing lows considered for lines
SUPPORT_BOUNCE_MIN_HORIZONTAL_TOUCHES = 2
SUPPORT_BOUNCE_BREAK_CLOSES = 3           # closes below support => line invalidated
SUPPORT_BOUNCE_MIN_SCORE = 50             # soft buy-zone score floor (0-100)
SUPPORT_BOUNCE_REQUIRE_SM_BUY = False     # True = only full Smart Money BUY signals
SUPPORT_BOUNCE_WEDGE_MIN_SEP = 20         # min bars between wedge anchors
SUPPORT_BOUNCE_WEDGE_MAX_PIVOTS = 8
SUPPORT_BOUNCE_BOTTOM_TOL_PCT = 2.0       # bottoms must match within this %
SUPPORT_BOUNCE_BOTTOM_MIN_SEP = 15        # min bars between consecutive bottoms
SUPPORT_BOUNCE_BOTTOM_MAX_UP_PCT = 5.0    # only freshly bounced (≤5% above bottoms)
SUPPORT_BOUNCE_BOTTOM_MAX_PIVOTS = 10     # recent swing lows scanned for W/triple
SUPPORT_BOUNCE_PATTERN_MIN_SEP = 18       # min bars between triangle/flag anchors
SUPPORT_BOUNCE_PATTERN_MAX_PIVOTS = 6
SUPPORT_BOUNCE_TRIANGLE_FLAT_SLOPE = 0.00012  # "flat" side of ascending/descending triangle
SUPPORT_BOUNCE_FLAG_POLE_LOOKBACK = 60
SUPPORT_BOUNCE_FLAG_POLE_MIN_PCT = 8.0    # min prior rally to qualify as pole
SUPPORT_BOUNCE_FLAG_MIN_SEP = 8
SUPPORT_BOUNCE_FLAG_MAX_BARS = 40         # max consolidation length after pole
SUPPORT_BOUNCE_CUP_MIN_BARS = 40
SUPPORT_BOUNCE_CUP_MAX_BARS = 160
SUPPORT_BOUNCE_CUP_MAX_UP_PCT = 8.0       # handle bounce still near handle low

# Breakout-pattern quality (triangles/wedges/flags/pennants breaking above
# resistance): require either a re-test of the broken level, or that price
# hasn't run too far without one — avoids surfacing stocks that already
# moved away with no re-test to anchor a stop against. Also rewards a
# high-volume, strong-close breakout bar.
SUPPORT_BOUNCE_VOLUME_SMA_PERIOD = 20
SUPPORT_BOUNCE_MAX_BREAKOUT_DIST_PCT = 6.0    # exclude un-retested breakouts extended past this
                                                # (was 15.0 — let stocks that already ran 15%
                                                # past resistance through; this is the main
                                                # source of "already moved" results)
SUPPORT_BOUNCE_RETEST_MAX_BARS = 25           # bars allowed for a re-test after breakout (~5 weeks)
SUPPORT_BOUNCE_RETEST_BAND_PCT = 3.0          # % band around the broken level for a re-test
SUPPORT_BOUNCE_MIN_CLOSE_STRENGTH = 0.6       # close in the top 40% of the bar's range = "strong"
SUPPORT_BOUNCE_VOLUME_SPIKE_MULT = 1.5        # breakout volume >= this x SMA counts as "high volume"
SUPPORT_BOUNCE_MAX_RSI = 75.0                 # reject buy-zone setups already this overbought (fakeout/reversal risk)
SUPPORT_BOUNCE_MIN_RR = 1.2                   # reject target-too-close-to-stop setups (already-too-extended past support)

# Final buy-zone gate — applied uniformly to EVERY result (pattern-based buy
# zone AND raw Pine Smart Money BUY/SELL alike). Pine's BUY signal alone has
# no notion of "distance from previous support", so without this a stock
# already 20%+ past its support could still surface just because Pine fired
# BUY on unrelated momentum grounds — this closes that loophole.
SUPPORT_BOUNCE_BUY_ZONE_MAX_PCT = 7.0          # current price must be within this % of support
SUPPORT_BOUNCE_PROXIMITY_PENALTY_MULT = 2.5    # score points lost per % away from support
SUPPORT_BOUNCE_REQUIRE_NON_BEARISH_TREND = True  # hard-gate out htf_trend == bearish (-1)

# ---------------------------------------------------------------------------
# My Trades tracking — whether scanners auto-add every signal they produce
# (darvax breakouts, episodic pivot triggers, stock for day BUYs) to My Trades, versus only tracking what you explicitly click
# "☆ Track" on. Off by default: My Trades should reflect trades YOU chose to
# track, not every signal the scanners happened to produce.
AUTO_TRACK_ENABLED = False

# ---------------------------------------------------------------------------
# DarvaX — proper Darvas Box construction (Nicolas Darvas's 3-session-stall
# top/bottom rule) with Amitabh Jha's "DarvaX" Indian-market overlay: bias
# toward stocks near their all-time high, tiered EMA stop-loss reference,
# never average down. Runs on DAILY candles (the box mechanic + "enter above
# previous day high" trigger are both daily-native, unlike Swing Trade's
# weekly-only resistance breakout).
# ---------------------------------------------------------------------------
DARVAX_UNIVERSE = "nifty200"          # "nifty50" | "nifty100" | "nifty200" | "nifty500"
DARVAX_LOOKBACK_DAYS = 400            # enough daily history for box formation + ATH context
DARVAX_CONFIRM_BARS = 3               # Darvas's "3 sessions without a new high/low"
DARVAX_BREAKOUT_LOOKBACK_DAYS = 20    # surface boxes that broke out in the last N sessions
                                        # (was 5 — too tight: real examples like MUFIN/EMMVEE/
                                        # CENTUM had valid, still-un-invalidated breakouts 17-56
                                        # bars old that got excluded purely on recency, not quality)
DARVAX_VOLUME_SMA_DAYS = 20
DARVAX_VOLUME_MULT = 1.5              # "surge in volume" gate on the breakout bar
DARVAX_MAX_BOX_AGE_DAYS = 90          # ignore boxes that took absurdly long to form
DARVAX_EMA_TIERS = {                  # p.7 of the deck: SL reference by holding style
    "very_short_term": 5,
    "swing": 10,
    "positional": 20,
    "investor": 200,
}
DARVAX_MIN_SCORE = 30                 # soft quality-score floor (0-100)
# Rule 1 pre-filter ("Look for a stock in a strong uptrend" — DarvaX
# ClassRoom deck): hard-excludes boxes not preceded by a real uptrend,
# rather than just soft-scoring them lower via dist_from_ath_pct. Requires
# price above a RISING EMA at the moment the box top formed.
DARVAX_UPTREND_EMA_PERIOD = 50
DARVAX_UPTREND_LOOKBACK_BARS = 20     # how far back to confirm the EMA has actually been rising
# Drop TRIGGERED rows already this far past the breakout close - a stock
# that ran 20%+ past its box top isn't a fresh setup anymore, it's a
# continuation move with a stop-loss (box bottom) now far below current
# price. Does NOT apply to
# BREAKOUT (today) or INVALIDATED rows - those stay visible regardless.
DARVAX_MAX_EXTENSION_PCT = 12.0
# "At least 3 to 5 touches inside the box (more is better)" - a base that's
# only been tagged once or twice on each side isn't proven range support/
# resistance yet, just a couple of quiet bars. Hard-excludes boxes with
# fewer touches than this; the score formula also rewards MORE touches
# beyond the minimum (see evaluate_symbol_darvax's quality calc).
DARVAX_MIN_BOX_TOUCHES = 3
DARVAX_TOUCH_BAND_PCT = 1.0    # how close (% of level) counts as "touching" the box top/bottom
# Boxes still in force (no breakout yet) are listed too (2026-12-10):
# NEAR_TOP = close within this % of the box top, else IN_BOX.
DARVAX_NEAR_TOP_PCT = 3.0
DARVAX_MAX_OPEN_BOX_HEIGHT_PCT = 25.0   # skip very wide open boxes
# Telegram message when a stock closes above its box top (BREAKOUT today),
# once per stock per breakout day, during the scan window only. The user
# asked for this explicitly, so it sends even while
# TELEGRAM_PAUSE_OTHER_PAGES is on.
DARVAX_SEND_TELEGRAM = True

# Weekly variant — same box state machine, run on weekly-resampled candles.
# The deck explicitly prefers this over daily ("the higher the timeframe,
# the higher the respect") since a weekly 3-bar stall represents 3 WEEKS of
# real consolidation, not 3 days — far fewer, much higher-conviction boxes.
DARVAX_WEEKLY_LOOKBACK_DAYS = 900          # ~3.5y daily -> enough weekly bars for long bases
DARVAX_WEEKLY_CONFIRM_BARS = 3             # same 3-session-stall rule, on weekly bars
DARVAX_WEEKLY_BREAKOUT_LOOKBACK_WEEKS = 10  # surface boxes that broke out in the last N weeks
                                              # (was 4 — same recency issue as the daily lookback)
DARVAX_WEEKLY_VOLUME_SMA_WEEKS = 20
DARVAX_WEEKLY_VOLUME_MULT = 1.5
DARVAX_WEEKLY_MAX_BOX_AGE_WEEKS = 26       # ~6 months
DARVAX_WEEKLY_MIN_SCORE = 30
DARVAX_WEEKLY_UPTREND_EMA_PERIOD = 30      # weekly EMA30 ~ daily EMA150, a similar "real trend" bar
DARVAX_WEEKLY_UPTREND_LOOKBACK_BARS = 10
DARVAX_WEEKLY_MAX_EXTENSION_PCT = 12.0
DARVAX_WEEKLY_MIN_BOX_TOUCHES = 3
DARVAX_WEEKLY_TOUCH_BAND_PCT = 1.5     # weekly bars are noisier per-bar, so a slightly wider band

# ---------------------------------------------------------------------------
# Episodic Pivot (delayed EP) — Ankur Patel's method ("Master In One" podcast /
# Swing Trading Simplified): a NEGLECTED stock reacts to a surprise catalyst
# (results, new order, policy change, promoter change, black-swan news) with
# a big one-day move on unusually heavy volume ("day-0"), then a tight
# range-contraction pullback candle forms — THAT candle's high is the
# (delayed) entry trigger, its low the stop. Indian circuit filters make it
# unsafe to buy day-0 itself, hence "delayed". See episodic_pivot.py.
# ---------------------------------------------------------------------------
EP_UNIVERSE = "nifty50"                # "nifty50" | "nifty100" | "nifty200" | "nifty500" | "fno"
EP_LOOKBACK_DAYS = 400                 # daily history needed: 50D RVOL avg + neglect window + EMA/ATR warmup

# "Surprise" gate — no big move in the window BEFORE day-0 (else the news was
# already priced in and it isn't a surprise to fund houses / retail).
# Podcast, verbatim: "if before the earnings, if the stock is moving 30% in
# the first week... it is a simple thing that there is no surprise element."
EP_NEGLECT_LOOKBACK_DAYS = 10
EP_NEGLECT_MAX_PRIOR_MOVE_PCT = 30.0

# Day-0 reaction gate — big move, up-close, and heavy volume vs the stock's
# OWN 50-day average (the "R_Vol" the podcast tracks via the free SSK
# indicator; podcast examples ran 1000-11000%). Both numbers below are
# verbatim from the podcast: "either 5.5+... if any stock 5.5% got closed
# and 3 times volume... how much is R_Vol in this? 1131... if R_Vol is
# above 300 then it is enough."
EP_MIN_DAY0_MOVE_PCT = 5.5              # verbatim podcast floor (5%-circuit stocks are excluded separately by EP_MIN_RVOL_MULT/close-strength naturally being hard to hit at 5%)
EP_MIN_RVOL_MULT = 3.0                 # >= 300% of the 50-day average volume (verbatim: "R_Vol above 300 then it is enough")
EP_RVOL_AVG_PERIOD = 50
EP_MIN_CLOSE_STRENGTH = 0.6            # close must sit in the top 40% of the day's range (rejects doji/fade days)

# Delayed entry — track the latest un-broken tight/small-range candle formed
# after day-0, up to EP_LOOKFORWARD_DAYS out. Its high = entry, its low = stop.
EP_LOOKFORWARD_DAYS = 20
EP_TIGHT_RANGE_MAX_PCT = 3.0           # (high-low)/close <= this % counts as "tight"
EP_TIGHT_RANGE_MAX_ATR_MULT = 0.8      # ...or <= this x ATR(14), whichever is looser
EP_TIGHT_RANGE_NEAR_EMA_PCT = 6.0      # scoring bonus only (not a hard gate) — "closer to 10 EMA = better reward"

# Risk/reward — GATING target is a genuine technical projection (the day-0
# candle's own range/"flagpole" projected up from entry, "trade it like a
# flag"), so risk_reward is always a real computed ratio, never a fixed
# multiple of the stop that would make the R:R gate a tautology (this is the
# deliberate fix for the confidence-vs-R:R mismatch flagged in the
# signal_engine app). Setups failing either gate are dropped, not shown.
#
# Ankur's OWN stated exit convention is different and NOT what gates the
# scanner: a flat 1:3 ("you have to exit in 1:3... take out my first 50%
# quantity in 1:3... trail half with 20 EMA"). We still SURFACE that number
# (target_1_3 field) for reference/Telegram alerts — it just isn't what
# decides whether a setup appears in the list.
EP_MAX_STOP_PCT = 4.0                  # hard risk cap (podcast: 2.5% if screen-active, 4% if part-time)
EP_TARGET_FLAGPOLE_MULT = 1.0          # gating target = entry + this x (day-0 high - day-0 low)
EP_TARGET_R_MULT_INFO = 3.0            # informational only: Ankur's literal 1:3 partial-booking target = entry + this x risk
EP_TRAIL_EMA_PERIOD_INFO = 20          # informational only: EMA he trails the back half below ("50 will be too late, I will say 20")
EP_MIN_RR = 1.5
EP_MIN_SCORE = 40                      # 0-100 composite quality floor (volume shock + move size + close strength + tightness + EMA proximity)

# Round-trip invalidation: an EP's entire premise is a surprise repricing
# that STAYS repriced. If price has since fallen back below where the day-0
# move even started (its own open), the market has erased the surprise and
# the setup is dead - no longer "delayed entry into a fresh pivot", just a
# stock in a downtrend that happens to have an old volume spike somewhere in
# its lookback window. A small buffer (not a strict >=) avoids killing a
# setup on ordinary single-day noise right at the day-0 open level.
EP_MAX_GIVEBACK_BELOW_DAY0_OPEN_PCT = 5.0

# Broader trend hard gate: reject a setup if today's close is below its own
# EP_KELL_TREND_SMA-period (50-day) SMA - i.e. the stock isn't in an
# intermediate-term uptrend, whatever the immediate day-0/pullback pattern
# looks like. Catches a day-0 spike that happened as a mere bounce partway
# down an already-established downtrend (e.g. TIINDIA/VMM, Sep 2026: day-0
# still above its own open per the giveback check above, yet the stock is
# clearly making lower highs/lower lows on the daily since its July peak).
# This condition already existed as a SOFT scoring bonus (EP_KELL_TREND_*);
# this flag promotes it to a hard requirement as well. Set False to restore
# the original soft-only behavior.
EP_REQUIRE_ABOVE_TREND_SMA = True

# "Don't chase" — if the breakout day gaps open more than this % above the
# tight candle's high, skip it (podcast: wait for the next low-risk chance
# rather than paying up for an already-extended gap).
EP_MAX_CHASE_GAP_PCT = 3.0
EP_TRIGGER_MAX_STALE_DAYS = 3          # a breakout older than this drops back out of the TRIGGERED list

EP_SEND_TELEGRAM = True
EP_ALERT_INTERVAL_MINUTES = 15         # server-side background recheck cadence for fresh EP breakouts, market hours only (same cadence as TRENDING_ALERT_INTERVAL_MINUTES)

# ---------------------------------------------------------------------------
# Oliver Kell overlay — his "price cycle" (blow-off / correction / base /
# breakout / trend) and EMA-stack trend-context system, layered on top of
# the EP core above rather than replacing it. Per the 2026-08-22 decision:
# the trend-context check is a SOFT scoring bonus (does not reject setups —
# EP's existing hard gates are stop_pct/RR/score only), and the EMA-break
# exit is evaluated as a 3rd backtest variant (see ep_backtest.py) before
# it's ever allowed to drive the live scanner's actual exit logic.
# ---------------------------------------------------------------------------
EP_KELL_EMA_FAST = 10                  # same as episodic_pivot.py's existing ema10 (momentum line)
EP_KELL_EMA_SLOW = 20                  # "base/pullback support" line
EP_KELL_TREND_SMA = 50                 # mid-trend validation line (Kell's "50 SMA")

# Trend-stack scoring bonus — awarded when 10 EMA > 20 EMA > 50 SMA at the
# pivot candle (Kell: "above key MAs" / "10/20 EMA stacked = trend intact").
# Soft signal only: a setup failing this still appears, just scores lower.
EP_KELL_TREND_SCORE_WEIGHT = 10.0      # out of the composite 0-100 score
EP_KELL_TREND_SCORE_PARTIAL = 4.0      # awarded for "above 20 EMA" alone if not fully stacked

# Pullback-to-EMA proximity — separate from the existing generic
# EP_TIGHT_RANGE_NEAR_EMA_PCT bonus (which measures distance from EMA10
# only); this additionally rewards the pivot candle's LOW sitting near/
# above the 20 EMA specifically (Kell: "pullback entry zone = 10/20 EMA,
# must hold as support").
EP_KELL_PULLBACK_EMA20_MAX_PCT = 4.0   # pivot low within this % of EMA20 => full bonus
EP_KELL_PULLBACK_EMA20_SCORE_WEIGHT = 8.0

# Blow-off flag — informational only (like target_1_3), never gates.
# Kell: "far from 10 EMA + volume spike => take profit / reduce."
EP_KELL_BLOWOFF_MIN_DIST_FROM_EMA10_PCT = 12.0
EP_KELL_BLOWOFF_MIN_VOLUME_MULT = 2.0  # x the 50-day average (reuses EP_RVOL_AVG_PERIOD)

# ADD-on (pyramiding) badge — informational only. A later tight-candle
# breakout for a symbol that already has an earlier, still-valid (price
# still above its stop) EP trigger is flagged ADD rather than a fresh,
# unrelated signal — same idea as Kell's "new base forms -> add on
# breakout" position-building step.
EP_KELL_ADD_ON_ENABLED = True

# ---------------------------------------------------------------------------
# Trade simulation rules
# ---------------------------------------------------------------------------
ENTRY_ON = "next_open"          # enter at next trading day's open after signal
TARGET_MIN_PCT = 10.0            # informational floor — used to tag trades in results
TARGET_MAX_PCT = 15.0            # hard take-profit target
MAX_HOLDING_DAYS = 60            # force-exit (time stop) if target never hit
STOP_LOSS_PCT = None             # None = no stop loss (not specified in the screen);
                                  # set e.g. -8.0 to add one

# ---------------------------------------------------------------------------
# Kite API rate limiting / caching
# ---------------------------------------------------------------------------
REQUESTS_PER_SECOND = 2.5        # stay under Kite's ~3 req/sec historical-data limit
CACHE_DIR = "cache"
ACCESS_TOKEN_FILE = "cache/access_token.json"

RESULTS_DIR = "results"

# Chart links (2026-12-10): every "chart" link now opens the app's own Vela
# chart page /chart/<SYMBOL> (see charts.py). Telegram alerts need an absolute
# URL, so they are prefixed with APP_PUBLIC_URL (override with the
# SCANNER_PUBLIC_URL env var; set "" to send bare /chart/... paths).
APP_PUBLIC_URL = "https://scanner.lycogent.com"

# Legacy TradingView settings - no longer used for links (kept for reference).
# interval: "D" = daily (matches most scanners). Use "5" / "15" for intraday.
# Optional TRADINGVIEW_CHART_ID = your saved layout id from the TV URL
#   https://in.tradingview.com/chart/<THIS_ID>/
# so zoom, indicators, and theme from that layout are reused.
TRADINGVIEW_BASE_URL = "https://in.tradingview.com/chart/"
TRADINGVIEW_INTERVAL = "D"
# Leave empty for a public chart link (works without owning a layout).
# Set only if the layout is yours and you'll stay logged into TradingView,
# or if you've enabled sharing / published it.
TRADINGVIEW_CHART_ID = ""


# ---------------------------------------------------------------------------
# Breakout Radar — 8th tab (RS quadrant + PDH/PDL breach + multi-timeframe
# ORB + Money Flow), benchmarked against a commercial F&O screener. See
# breakout_radar.py's module docstring for exactly how each field is
# computed (and which parts are documented proxies vs. exact matches).
# ---------------------------------------------------------------------------
BREAKOUT_RADAR_UNIVERSE = "fno"           # "nifty50"|"nifty100"|"nifty200"|"nifty500"|"fno"
BREAKOUT_RADAR_LOOKBACK_DAYS = 200        # calendar days of daily history to fetch per symbol
BREAKOUT_RADAR_RS_TREND_EMA = 20          # RS-ratio's own EMA period (the "level" read)
BREAKOUT_RADAR_RS_MOMENTUM_LOOKBACK = 10  # trading days, RS-ratio ROC (the "momentum" read)
BREAKOUT_RADAR_ORB_WINDOWS = [5, 15, 30, 45, 60]   # minutes, all shown at once
BREAKOUT_RADAR_INTRADAY_INTERVAL = "5minute"       # candle size backing PDH/PDL + ORB + Money Flow
BREAKOUT_RADAR_RVOL_LOOKBACK = 20         # trading days, average-volume baseline for RVOL
BREAKOUT_RADAR_MTF_INTERVAL = "15minute"  # base candle for the 15m/30m/1h trend read (30m/1h are resampled from this)
BREAKOUT_RADAR_MTF_LOOKBACK_DAYS = 20     # calendar days of 15-min history fetched (warmup for EMA20+VWAP on all 3 TFs)
BREAKOUT_RADAR_STRIKES_AROUND_ATM = 1     # how many strikes either side of nearest-to-entry to also report

# Strength (-100..+100) / Confidence (0-100%) scoring — our own formula (not
# a port of any third-party Pine indicator's math, just built in the same
# spirit) feeding the "Top Picks" shortlist. See
# breakout_radar.compute_strength_confidence()'s docstring for exactly how
# these weights are used; they must sum to 1.0.
BREAKOUT_RADAR_STRENGTH_WEIGHTS = {
    "trend": 0.35,        # 15m/30m/1h trend agreement (higher TF weighted more)
    "momentum": 0.10,     # today's % change, capped below
    "volume_flow": 0.10,  # today's up-volume vs down-volume ratio (OVS)
    "structure": 0.15,    # confirmed bullish/bearish BOS or CHoCH
    "intraday": 0.30,     # 5-min VWAP + EMA 9/21/50 momentum score (see below)
}
BREAKOUT_RADAR_MOMENTUM_CAP_PCT = 3.0     # daily % move that maxes out the momentum component
BREAKOUT_RADAR_TOP_PICKS_MAX = 2          # default shortlist size for the "Top Picks" toggle

# Intraday momentum on 5-min candles — see
# breakout_radar.compute_intraday_momentum() and gbb_setups.py (a port of the
# user's "Setup Scanner [GBB]" TradingView script). Uses the SAME 5-min fetch
# as PDH/PDL/ORB/Money Flow, just started a few days earlier so EMA50, ATR,
# RSI and the swing pivots are warmed up at the open (still one request per
# symbol). Component weights sum to 1.0.
BREAKOUT_RADAR_EMA_WARMUP_DAYS = 7          # calendar days of 5-min history before today
BREAKOUT_RADAR_IM_WEIGHTS = {
    "gbb_setups": 0.35,    # GBB signals fired in the last GBB_FRESH_BARS bars / open GBB trade
    "vwap": 0.20,          # side of session VWAP + how long price has held that side today
    "ema_trend": 0.20,     # GBB trend (EMA21 vs EMA50 + EMA50 slope) + close/EMA9/EMA21 order
    "crossover": 0.10,     # last EMA9/21 cross direction (full credit if recent)
    "volume": 0.15,        # GBB volOk: last bar volume vs SMA20, signed by the other components
}
# GBB script inputs (its defaults; the opening range uses NSE hours instead
# of the script's New York session). Anything left out uses
# gbb_setups.GBB_DEFAULTS.
BREAKOUT_RADAR_GBB = {
    "atr_len": 14, "vol_mult": 1.0, "pv_len": 5,
    "stop_atr": 1.2, "r1": 1.0, "r2": 2.0, "r3": 3.0,
    "max_open": 1, "max_bars": 60, "reentry": 0, "one_way": True,
    "vwap_away": 6, "ema_window": 3, "brt_tol": 0.3, "brt_window": 20,
    "sweep_len": 20, "div_gap": 60,
    "or_minutes": 15, "session_start": "09:15", "session_end": "15:30",
}
# How much each GBB setup counts toward the gbb_setups component (the script
# itself treats them equally).
BREAKOUT_RADAR_GBB_SETUP_WEIGHTS = {"VWAP": 1.0, "EMA": 1.0, "B&R": 1.0, "SWEEP": 1.0, "DIV": 1.0, "ORB": 1.0}
BREAKOUT_RADAR_GBB_FRESH_BARS = 6           # a GBB signal counts fully for 6 bars (30 min on 5m)
BREAKOUT_RADAR_VWAP_EXTENDED_ATR = 3.0      # |price - VWAP| beyond N x ATR(5m) is flagged "extended"
BREAKOUT_RADAR_EMA_CROSS_RECENT_BARS = 12   # EMA9/21 cross within N bars (1h on 5m) = fresh
# Telegram alert for the Breakout Radar page ONLY (sent from the scan itself,
# so it works with the browser tab closed). A stock alerts when, in the latest
# scan during market hours, a GBB setup in BREAKOUT_RADAR_ALERT_SETUPS fired
# within the last BREAKOUT_RADAR_ALERT_MAX_BARS_AGO confirmed 5-min bars AND the
# intraday score does not point the other way; or when its intraday score is
# "strong" (BREAKOUT_RADAR_ALERT_ON_STRONG). Each (stock, setup, direction)
# alerts once per day (persisted in cache/alerted_keys.json).
BREAKOUT_RADAR_SEND_TELEGRAM = True
BREAKOUT_RADAR_ALERT_SETUPS = ["VWAP", "EMA"]   # any of VWAP, EMA, B&R, SWEEP, DIV, ORB
BREAKOUT_RADAR_ALERT_MAX_BARS_AGO = 2           # fresh = latest 3 confirmed bars (~15 min)
BREAKOUT_RADAR_ALERT_ON_STRONG = True           # also alert a newly "Strong" bullish/bearish score
BREAKOUT_RADAR_ALERT_INTERVAL_MINUTES = 5       # background rescan cadence, market hours only
BREAKOUT_RADAR_ALERT_MAX_PER_SCAN = 15          # safety cap on messages from a single scan
BREAKOUT_RADAR_IM_DIRECTION_MIN = 35        # |score| needed to call bullish/bearish
BREAKOUT_RADAR_IM_STRONG_MIN = 60           # |score| (plus GBB EMA trend + right side of VWAP) for "strong"

# ---------------------------------------------------------------------------
# Wick Sequence Breakout (WSB) scanner (see wick_sequence.py) — ported from
# a public TradingView Pine Script v6 indicator by Uncle_the_shooter
# (MPL-2.0). Needs real traded volume per bar, so it only ever scans
# equities/F&O stocks, never an index.
WSB_UNIVERSE = "fno"              # "nifty50"|"nifty100"|"nifty200"|"nifty500"|"fno"
WSB_INTERVAL = "15minute"          # 15m, not the Pine default's 1-5m — less noisy for Indian cash equities
WSB_LOOKBACK_DAYS = 15             # calendar days of 15-min history fetched for the LIVE scan
WSB_BACKTEST_LOOKBACK_DAYS = 120   # calendar days of 15-min history fetched per symbol for the backtest
WSB_BACKTEST_MONTHS = 3            # trailing window (trade ENTRY/breakout dates) the backtest reports on

WSB_WINDOW_SIZE = 5                # candles scanned for the wick-cluster count
WSB_MIN_WICK_BARS = 3              # min qualifying candles within the window
WSB_MIN_UPPER_WICK_BEAR = 45.0     # % of candle range - bearish wick shape
WSB_MAX_LOWER_WICK_BEAR = 25.0
WSB_MIN_LOWER_WICK_BULL = 45.0     # % of candle range - bullish wick shape
WSB_MAX_UPPER_WICK_BULL = 25.0
WSB_MAX_WAIT_BARS = 100            # formation cancelled if no breakout within N bars (0 = no limit)
WSB_USE_CLOSE_BREAKOUT = True      # breakout by close (conservative) vs intrabar high/low

WSB_USE_MIN_RANGE_FILTER = False   # ignore candles whose range is < ATR * WSB_MIN_ATR_MULT
WSB_MIN_ATR_MULT = 0.3
WSB_ATR_LEN = 14

WSB_USE_ABSORPTION = True          # count small-range/high-volume candles alongside wick candles
WSB_VOL_AVG_LEN = 20
WSB_ABS_VOL_MULT = 1.1
WSB_ABS_MAX_ATR = 0.6
WSB_ABS_CLOSE_PCT = 60.0

WSB_USE_MIXED = True               # "enough candles, but neither side dominates" formations
WSB_MAX_CONCURRENT_FORMATIONS = 2  # how many boxes can wait for a breakout per symbol at once

WSB_TP_ATR_PERIOD = 14             # independent of WSB_ATR_LEN, same separation the Pine original keeps
WSB_USE_ATR_SL = True
WSB_SL_ATR_MULT = 1.5
WSB_SL_PERCENT = 1.0               # used only when WSB_USE_ATR_SL is False
WSB_RR_TP1 = 1.0
WSB_RR_TP2 = 2.0
WSB_RR_TP3 = 3.0

# Backtest resolves every trade against TP3 (the Pine original's own
# "tpslExtreme" variable defaults to the furthest shown target) — a
# disclosed simplification, not a new partial-exit scheme. Change to
# "tp1" or "tp2" to backtest against a nearer target instead.
WSB_BACKTEST_EXIT_TARGET = "tp3"

# Telegram alerts fire for BOTH BUY and SELL confirmed breakouts, but only
# on this one universe — independent of whatever universe the dashboard's
# WSB tab happens to be showing — same reasoning as EP_UNIVERSE's default:
# Nifty 50 is small/liquid enough to alert on without flooding the chat.
WSB_SEND_TELEGRAM = True
WSB_ALERT_UNIVERSE = "nifty50"
WSB_ALERT_INTERVAL_MINUTES = 15   # server-side background recheck cadence, market hours only (same cadence as TRENDING/EP)

# ---------------------------------------------------------------------------
# Market data source (see data_source.py)
#   auto  - use Kite if today's login is valid, otherwise fall back to Yahoo
#           Finance instead of refusing to start (default)
#   kite  - Kite only (old behaviour: interactive login, exit if it fails)
#   yahoo - Yahoo Finance only (free, no login; no live option quotes)
# Set in scanner/.env, e.g. DATA_SOURCE=yahoo
# ---------------------------------------------------------------------------
DATA_SOURCE = os.environ.get("DATA_SOURCE", "auto").strip().lower()
YAHOO_REQUESTS_PER_SECOND = float(os.environ.get("YAHOO_REQUESTS_PER_SECOND", "4"))
