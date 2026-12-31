# Binance Futures Scanner

Scans Binance USDT crypto perpetuals, shortlists **up to 3 coins** and picks the **best 1**, or says **NO TRADE**.
It uses public data only. Scanning doesn't need an API key, and the scanner **can't place orders**. The
optional Gemini news check needs its own key.

**This is a research and paper-trading tool, not financial advice.** Futures trading can lose money quickly.
Passing the tests doesn't guarantee profit.

## Setup on another PC
Install Python 3.12, then run these in the project folder:

    py -3.12 -m venv .venv
    .venv\Scripts\python.exe -m pip install -r requirements.txt

## How to use it
**The easiest way:**
1. Double-click `4_dashboard.bat`. The dashboard opens at http://localhost:8765. Keep the black window open.
   It doesn't ask for an email.
2. Choose a **candle timeframe** (15m, 1h, 4h or 1d), press **Find the best coins now** and wait for the progress
   bar to finish.
3. Read the **Results** tab. Use the **Backtest** tab to see if the strategy is approved.

You can refresh or close the browser while it's scanning. The button doesn't open paper trades; use file 3 for that.
The dashboard only opens on this PC. Dashboard times use this PC's time zone.

You can also double-click these files:

| File | What it does |
|---|---|
| `1_update_and_backtest.bat` | Updates and checks the data, then runs the full backtest. The first download can take a long time. |
| `2_scan.bat` | Runs one scan. Use it within 30 minutes of a 4h candle closing (00:00, 04:00, 08:00, 12:00, 16:00 or 20:00 UTC). |
| `3_paper_trade.bat` | Scans after each 4h candle and runs paper trades. It only opens trades if the strategy is approved. |
| `4_dashboard.bat` | Opens the dashboard, which has the scan button. |
| `5_telegram.bat` | Runs the optional private Telegram bot. |
| `6_desktop_icons.bat` | Adds **Futures Scanner** and **Stop Futures Scanner** icons to your desktop. |
| `7_phone_alerts.bat` | Sets up phone alerts with the free ntfy app, then sends a test alert. |

Scans and data updates can't change the data at the same time. If one is already running, another will ask you
to wait, and file 3 will try again automatically. **Only open one copy of file 3**, and restart file 3 and the
dashboard if the code or rules change. You can open the dashboard while any of the other files is running.

To also track **unproven** setups in a separate fake-money account, run this instead of file 3:
`.venv\Scripts\python.exe -m analyzer.paper --research`

**Back up the `results` folder.** It holds your paper trades and the record of whether the holdout data has been
used. Git ignores this folder. Don't delete `holdout_used.json` to run the holdout test again.

## Candle timeframes
The dashboard can scan 15m, 1h, 4h or 1d candles. The rules are the same, counted in candles of the chosen
timeframe (for example, a 20-candle breakout), and the daily trend filter and 7-day exit don't change.

- **Only 4h is backtested.** Scans on 15m, 1h or 1d always say **NO TRADE**, and their coins are research only.
- Paper trading (file 3), `2_scan.bat` and Telegram's `/scan` always use 4h. To scan another timeframe from the
  command line, run `.venv\Scripts\python.exe -m analyzer.scan --timeframe 1h`.
- A signal is too old after 30 minutes, or after 15 minutes on 15m candles.
- The first scan on 15m, 1h or 1d downloads about 260 days of candles, so it's slower. On 1h, this took about
  2.5 minutes. On 15m, it can take about 10 minutes, and the signals may be too old by the time it finishes. Later
  scans only download new candles. These candles are saved in `data\klines_15m`, `data\klines_1h` and `data\klines_1d`.
- Short timeframes have smaller stops, so fees and slippage take a bigger share of each trade.

## Desktop icon, 4h schedule and phone alerts
Run `6_desktop_icons.bat` once. After that:

- Double-click **Futures Scanner** on your desktop. The dashboard starts with no window and opens in your browser.
  It doesn't scan until you choose a timeframe and press the scan button. Clicking the icon again just opens the page.
- After you scan, it scans **the same timeframe** again a minute after each of its candles closes: every 4 hours on
  4h, every hour on 1h, and so on. Scanning another timeframe switches to that one. When a scan finds coins, Gemini is asked
  about them, so 15m (up to 96 scans a day) can use a lot of Gemini requests.
- Double-click **Stop Futures Scanner** to turn it off. Messages are saved in `results\dashboard.log`.
- The PC must be on, awake and online. To keep it scanning, set Windows sleep to **Never** while plugged in
  (Settings > System > Power).

**Phone alerts (free, no account):**
1. Install the **ntfy** app on your phone (App Store or Google Play).
2. Run `7_phone_alerts.bat`. It saves a private topic name in `.env` and shows it.
3. In the ntfy app, tap **+** and subscribe to that topic name. Then press a key in the black window to send a test.
4. Restart the dashboard (Stop, then start the icon again).

You get a notification only when a scan finds a coin that **passed every rule** and its candle closed less than 30
minutes ago (15 on 15m). Watch-only coins, old signals, NO TRADE results and failed scans don't send anything, so no
message can also mean the PC was off or a scan failed: check the dashboard. Until the strategy passes its backtest,
every alert says **RESEARCH ONLY**. It includes coin prices, estimated profit/loss and Gemini's opinion. Gemini reviews
Python's picks; it doesn't choose the coins. **Anyone who knows the topic name can read your alerts, so don't share it.**
Alerts pass through ntfy's servers.

## Optional: Telegram bot
Use the scanner from your phone. The bot replies **only to your Telegram account** and can't place orders. Your PC
must be on, awake and online, but you don't need to open it to the internet.

1. In Telegram, open the official **@BotFather**, send `/newbot` and follow the steps. It gives you a bot token.
2. Run `notepad .env` in the project folder and add this line using your own token, then save:
   `TELEGRAM_BOT_TOKEN=your_token_here`
3. Double-click `5_telegram.bat` and keep its window open. The first time, it shows a message like `/start a1b2c3d4`.
4. Send that exact message to **your new bot** (not to BotFather). The bot now replies only to you.

Commands: `/scan`, `/status`, `/backtest`, `/paper` and `/help`. Only open one copy of file 5.

**Anyone with the token can control the bot and may see messages sent to it, so never share it or put it in chat.**
If someone else sees it, use BotFather to replace it, then update `.env`. Telegram bot chats aren't end-to-end
encrypted, and the results and fake balance are sent through Telegram. To pair a different account, stop the bot,
delete `results\telegram_owner.json` and start it again.

**Automatic Telegram scan alerts:** run `8_friend_telegram.bat` and follow its pairing instructions. Then restart the
dashboard and press **Scan** with **4h** selected. It will repeat the scan after each 4-hour candle and send
fresh coins that passed every rule to the paired Telegram chat (the same limits as phone alerts). Keep the PC awake and the dashboard running.

**GitHub Actions on a fork:** the `Trading Analyzer 4h Telegram scan` workflow can be started manually from the
repository's **Actions** tab and also runs every four hours. Actions are not given your local `.env`, and a fork does
not inherit secrets. In the fork's **Settings > Secrets and variables > Actions**, add `ALERT_BOT_TOKEN`,
`ALERT_TELEGRAM_CHATS` and `GEMINI_API_KEY` as repository secrets. Use the bot token and chat ID created by the
pairing process, plus your Gemini key. The first run downloads historical data and runs the backtest; it can take a
long time. Later runs reuse the cached data.

**Automatic local scans:** run `9_setup_local_telegram_schedule.bat` once after pairing Telegram. It creates a
Windows Task Scheduler task that scans five minutes after each 4-hour candle closes and sends
Telegram any fresh coins that passed every rule. It runs under your Windows account while you're signed in. Keep the PC online;
Task Scheduler can wake it if Windows power settings allow. To test or disable it, open Task Scheduler and find
`Trading Analyzer Telegram 4h Scan`.

## Optional: Gemini news check
After Python makes its decision, it checks the trade numbers again. Gemini can then rate recent news for each
shortlisted coin. **Gemini can't change or block a trade, and its rating isn't a chance of winning.**

1. Create a Gemini API key in Google AI Studio: https://aistudio.google.com/
2. In the project folder, run `notepad .env`, add this line using your own key, then save:
   `GEMINI_API_KEY=your_key_here`
3. Make sure the file is called `.env`, not `.env.txt`. Git ignores it. **Never share the key or put it in chat.**
4. Run `2_scan.bat`. If there are any shortlisted coins, the review appears below them and in the dashboard.

It uses `gemini-3.5-flash-lite`, because the larger Flash models timed out during setup. To use another model, add a line such as `GEMINI_MODEL=model-name` to `.env`. Usage
limits and prices can change, so check them in AI Studio. On the free tier, Google uses what you send to improve
its products. The scanner sends only coin names, directions, funding rates and public headlines, not your balance
or position size.

| Verdict | Meaning |
|---|---|
| SUPPORTS / NEUTRAL | The news supports the trade, or doesn't clearly affect it. |
| CAUTION / AVOID | The news may conflict with the trade. This is a warning, not an automatic block. |
| NO NEWS | No relevant headlines were found. **This doesn't mean the trade is safe.** |

Headlines come from a few public news feeds and cover up to the last 72 hours, so news about smaller coins is
often missing. Gemini can misunderstand headlines, so check the sources. To compare its verdicts with
paper-trade results, run `.venv\Scripts\python.exe -m analyzer.review --stats`. Don't rely on a verdict with
fewer than 30 closed trades.

## Ranks, profit and score
The dashboard and Telegram try to show three coins. Coins with a signal come first. Next are coins that passed the
trading rules but move almost the same way as a higher-ranked coin. If there are still empty spots, the coins
closest to a breakout are shown as **Watch only: no signal yet**. Their prices are estimates, they have no score or
news check, and they're never used for trades. Watch coins are only available with the breakout strategy, so there
can sometimes be fewer than three coins.

- **If target is hit / if stop is hit:** the estimated profit or loss using the fake balance. It includes fees and
  slippage, but not funding or price gaps. A trade can also close at the 7-day limit.
- **Strategy's backtest average:** the average result of all walk-forward trades, adjusted to this trade's planned
  loss. It's the same strategy average for every coin, not a forecast. Below zero means the strategy lost money.
- **Ranking score:** up to 50 points for signal strength, 30 for the coin's past results and 20 for low trading
  costs. It only compares coins and **isn't a chance of winning**.

## Cross-check and recommendation
After Python's scan finishes, the dashboard, Telegram `/scan` and `2_scan.bat` check every coin Python chose.
Gemini doesn't choose its own coins: it only gives its opinion on Python's.

- **Python runs the same 13 checks on every coin:** 7 check the trading rules, 4 check the live spread, price
  movement, stop/target and size, 1 checks signal age, and 1 checks backtest approval. Signal age and approval are
  checked again whenever results are shown. The other 11 show what was true during the scan.
- **RECOMMENDED (paper trading only)** means all 13 checks passed **and** it's one of Python's current paper-trade
  signals. Everything else is **NOT RECOMMENDED**, even if it passed 12 of 13 checks or couldn't be checked.
- **Gemini reviews Python's coins** using closed 4h and 1d candles and says AGREE, DISAGREE or UNSURE. This
  opinion is untested, can be wrong, and doesn't change the checks, the result or any paper trades.
- Watch-only coins don't have a signal yet, so they aren't recommended.
- **The number of checks passed isn't a win rate or a chance of profit.** Some checks matter more than others.

## Previous signals
The **Previous signals** tab shows when each signal was first and last seen, with its prices, estimated results and
score from when it was first seen. Each coin is listed once per direction and 4h candle, and watch-only coins
aren't included. **These are records, not trades to take now**, and they don't show whether the target or stop was
hit. They're saved in `results\signal_history.jsonl`.

## Results
- **LONG / SHORT:** the strategy is approved, and the signal is fresh and passed every check. Paper trade only.
- **NO TRADE:** nothing passed, the signal is too old, or the strategy isn't approved. Any coins still listed are
  for research only.
- **DATA ERROR:** data is missing, invalid or out of date. Don't use any earlier signal.

The **ranking score is not a chance of winning**. It only compares setups with each other. **R** is the result
compared with the planned loss: +2R means a profit of twice the planned loss.

## The rules (`analyzer/strategy.py`)
There are three strategies, and **only one is used at a time**. The backtest chooses one strategy and one group of
settings using past data. If none made money in that data, it doesn't trade.
- **Breakout:** a closed 4h candle breaks the previous 20- or 55-candle high or low in the direction of the daily
  trend, with volume at least 1.2 times average.
- **Pullback:** in a daily uptrend, the 4h RSI dips below 35 or 45, then rises back to or above that level. SHORT is
  the opposite.
- **Reversion (range):** when the 20-day and 50-day EMAs are within 3% of each other, price closes outside its
  Bollinger Bands, then closes back inside.
- **Daily trend (breakout and pullback):** up means the last complete day closed above its 50-day EMA and the
  20-day EMA is above the 50-day EMA. Down is the opposite.
- **All strategies:** volatility must be within limits, and recent funding can't cost too much.
- **Exit:** the stop is 2 or 3 ATR from entry (always 2 for pullback and reversion). The target is 2 or 3 times the
  stop distance (1 or 1.5 for reversion). Trades close after 7 days if neither is hit.
- **Loss protections:** wait 1 day before trading the same coin again. Pause all new trades for 2 days after 3
  stop-losses within 7 days, or for 7 days after a 4% account drop from trades closed within 30 days.
- **Ranking:** 50% current strength, 30% the coin's past results after costs (pulled towards zero when there are
  few trades), and 20% trading cost.
- **Paper risk:** about 0.5% planned loss per trade including estimated fees and slippage, 2x maximum position
  size, and one open trade at a time. Funding and price gaps can make a loss bigger.

**Filters tested on 2026-12-31 and not added:** each was chosen before testing and run through the walk-forward test.
The holdout data wasn't used. None passed every check. Average result per trade, against -0.006 R for the current rules:
follow BTC's trend -0.013 R; most coins trending the same way -0.062 R; stronger or weaker than BTC over 30 days
-0.024 R; 7, 30 and 90-day price moves all agree +0.039 R (a loss with double costs or without its best period); skip
times when BTC is very volatile -0.019 R; BTC trend plus strength against BTC -0.199 R.

## How it's tested
- Coins are chosen using only the volume and history available on each past date.
- Settings are chosen using 12 months of data, then tested on the next 3 months. This repeats over time.
- The last 6 months of the test data (May-Oct 2026) are used **once**, and only if walk-forward testing passes.
- Costs per side are 0.05% for fees and 0.05% for slippage. Funding costs are included, but funding income isn't.
  There's also a double-cost test.
- Before the backtest, `analyzer/check.py` checks a sample of coins for future data in signals and makes sure the
  indicators have enough history.
- The backtest and paper trading use the same loss protections.
- If the stop and target are both hit in one candle, the stop counts first.
- If the rules change, the old approval stops working. Don't keep changing rules until they pass: that makes the
  result misleading.

## Known limits
- Delisted coins are included only if Binance's API still lists them, so some are missing. This can still make
  results look a little better than they should.
- Live checks for spread, price movement, 24h volume and order size aren't in the backtest. They can only remove
  trades, but that can change which coin is picked, so live results may differ.
- Historical prices come from 4h candles. Real fills can be worse, especially during fast moves.
- Exit prices use last-traded prices, while Binance uses mark price for liquidation.
- Paper trading starts checking for exits from the first full minute after entry.
- Your PC must be on and online. If it's off, paper trading catches up on the open trade when it restarts, but it
  can't open trades for the candles it missed.
- If Binance's data is blocked where you are, the scanner stops. Don't try to get around the block.

## Run the tests
`.venv\Scripts\python.exe -m pytest -q tests`
