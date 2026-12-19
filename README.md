# Groww EMA-crossover bot (via OpenAlgo)

A small daily swing-trading bot for NSE stocks. It runs on your AWS Lightsail
server and sends orders to **OpenAlgo** (open-source, self-hosted), which places
them on your **Groww** account.

```
bot.py  ──>  OpenAlgo server (same Lightsail box)  ──>  Groww Trade API
```

**Strategy:** daily candles. BUY when the 20-day EMA crosses above the 50-day EMA
and price is above the 200-day EMA. SELL when the 20 crosses back below the 50,
or the price falls 8% below the bot's buy price. Delivery (CNC) only: no
leverage, no F&O, no shorting. Every number is in `settings.toml`.

**Not financial advice.** Simple crossover systems often lose money after costs.
Backtest first, then dry-run, then OpenAlgo Analyzer mode, and only then real money.

---

## 1. Lightsail: static IP (needed by SEBI rules for API orders)

1. Lightsail console → **Networking** → **Create static IP** → attach it to your instance.
2. Note the IP. You will whitelist it at Groww in step 2.
3. Set the server clock to IST so cron times are simple:
   `sudo timedatectl set-timezone Asia/Kolkata`

## 2. Groww: API key + whitelist the IP

1. Go to <https://groww.in/trade-api> → **Getting Started** → log in.
2. **Generate API Token → Generate API Keys**, name it `OpenAlgo`. Copy the key and secret.
3. Click **Add/Update Static IP** and enter your Lightsail static IP.
4. Groww's Trade API is a paid subscription. Check it is active on your account.

## 3. Install OpenAlgo on the server

Follow the official guide at <https://docs.openalgo.in> (it has an Ubuntu
production installer). The short version:

```bash
git clone https://github.com/marketcalls/openalgo.git
cd openalgo
pip install uv
cp .sample.env .env
nano .env        # set at least:
#   BROKER_API_KEY    = 'your_groww_api_key'
#   BROKER_API_SECRET = 'your_groww_api_secret'
#   REDIRECT_URL      = 'http://127.0.0.1:5000/groww/callback'
uv run app.py
```

**Keep the dashboard off the public internet.** Don't open port 5000 in the
Lightsail firewall. From your laptop, reach it through an SSH tunnel:

```bash
ssh -L 5000:127.0.0.1:5000 ubuntu@YOUR_STATIC_IP
# then open http://127.0.0.1:5000 in your browser
```

In the OpenAlgo dashboard: create your account, connect Groww, and copy the
**OpenAlgo API key** (Dashboard → API Key). Broker sessions expire, so log in to
Groww through OpenAlgo each trading morning. Groww's key-and-secret flow needs
a daily approval.

## 4. Install this bot

```bash
cd ~
unzip groww-bot.zip && cd groww-bot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env && chmod 600 .env
nano .env        # paste the OpenAlgo API key
```

## 5. Roll it out in stages

| Stage | settings.toml | .env | OpenAlgo Analyzer | What happens |
|---|---|---|---|---|
| A. Backtest | – | – | – | `python backtest.py` on 2021→today history |
| B. Dry run | `mode = "dry"` | – | any | Logs signals and "WOULD BUY/SELL". Sends nothing |
| C. Sandbox | `mode = "live"` | `LIVE_TRADING_CONFIRM=YES` | **ON** | Orders go to OpenAlgo's simulator. Run 2–4 weeks |
| D. Real | `mode = "live"` | `LIVE_TRADING_CONFIRM=YES` | **OFF** | Real orders on Groww |

Toggle Analyzer mode in the OpenAlgo dashboard. The bot prints which mode
OpenAlgo is in at the start of every run, e.g. `OpenAlgo analyzer=OFF (REAL orders)`.

```bash
.venv/bin/python backtest.py          # stage A
.venv/bin/python bot.py --force       # run once now (stage B/C/D)
tail -f logs/bot.log
```

## 6. Schedule it (once a day, 15:10 IST, Mon–Fri)

```bash
crontab -e
10 15 * * 1-5  cd /home/ubuntu/groww-bot && .venv/bin/python bot.py >> logs/cron.log 2>&1
```

It uses the live price at 15:10 as "today's close", so orders fill before the
15:30 close. On weekends it does nothing, and it won't run twice in one day.

## Safety features

- **Kill switch:** `touch ~/groww-bot/STOP` and the bot does nothing until you delete the file.
- **Only touches its own trades.** It tracks what it bought in `bot_state.json`
  and only sells those shares, never your other Groww holdings. Before selling,
  it checks the real account and never sells more than you actually hold.
- Max open positions, max orders per run, rupees per trade, daily loss limit,
  and a cash check before each buy.
- Live mode refuses to run unless `.env` has `LIVE_TRADING_CONFIRM=YES`.
- Dry runs keep a separate pretend book (`dry_state.json`).

## Files

| File | What it does |
|---|---|
| `settings.toml` | Watchlist, EMA lengths, stop-loss, risk limits, mode |
| `bot.py` | The daily run |
| `backtest.py` | Backtest. Signals on the close, fills at the next day's open, with costs |
| `strategy.py` | Indicator and signal logic (edit this to change the strategy) |
| `data.py` | Daily candles from OpenAlgo or CSV |
| `tests/` | Offline tests with a fake broker: `.venv/bin/python -m pytest -q` |

## Known limits

- The bot records the buy price as the price when it sent the order, not the
  exact fill. Check the real fills in Groww or OpenAlgo's order book.
- On market holidays that fall on weekdays, cron still runs. The bot ignores
  the holiday's price, but OpenAlgo may reject orders. That's harmless.
- The backtest uses an estimated cost (`cost_pct_per_side`). Adjust it against a real Groww contract note.
