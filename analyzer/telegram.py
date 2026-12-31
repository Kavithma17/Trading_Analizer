"""Private Telegram bot. It only replies to its owner and can't place orders.

python -m analyzer.telegram
Needs TELEGRAM_BOT_TOKEN in .env. The first time, it shows a pairing code on this PC.

Telegram puts the bot token in the web address, so never print a request's address or
the full text of a connection error.
"""
import hmac
import secrets
import time

import requests

from . import config as C
from . import state
from .data import write_json
from .job import ScanJob
from .lock import is_busy
from .review import setting

API = "https://api.telegram.org/bot"
MAX_COMMAND_AGE_S = 120  # ignore old commands sent while the bot was off
MAX_PAIRING_TRIES = 5
HELP = """Futures Scanner (paper trading only)

/scan - look for the best coins now
/status - show Python's latest result
/backtest - show the backtest results
/paper - show the paper trades
/help - show this list

This bot can't place orders. The scores and ratings aren't chances of winning."""


class TelegramError(RuntimeError):
    """Temporary problem: try again."""


class SetupError(RuntimeError):
    """Needs the user to fix something: stop."""


class Api:
    def __init__(self, token):
        self._base = f"{API}{token}/"

    def call(self, method, read_timeout=20, **body):
        try:
            r = requests.post(self._base + method, json=body, timeout=(10, read_timeout))
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            # "from None" matters: the original error can include the token.
            raise TelegramError(f"connection problem ({type(e).__name__})") from None
        if r.status_code in (401, 404):
            raise SetupError("Telegram didn't accept the bot token. Check TELEGRAM_BOT_TOKEN in .env.")
        if r.status_code == 409:
            raise SetupError("This bot is already running somewhere else, or it has a webhook set.")
        if r.status_code == 429:
            time.sleep(min(int(data.get("parameters", {}).get("retry_after", 5)), 60))
            raise TelegramError("Telegram asked the bot to slow down")
        if not data.get("ok"):
            raise TelegramError(f"HTTP {r.status_code}")
        return data["result"]

    def send(self, chat_id, text):
        # Plain text only (no parse_mode), because headlines and Gemini's replies are untrusted.
        self.call("sendMessage", chat_id=chat_id, text=text[:4000], link_preview_options={"is_disabled": True})


def when(ms):
    return time.strftime("%d %b %Y, %I:%M %p", time.localtime(ms / 1000))


def verdict_text(x):
    v = x["verdict"]
    text = f"{v['result']}: {v['summary']}" + ("" if v["recommended"] else f"\n{v['why'][:300]}")
    if x.get("opinion"):
        text += f"\nGemini candle opinion: {x['opinion']['opinion']}. {x['opinion']['reason'][:200]}"
    return text


def scan_text():
    r = state.scan_view()
    if r is None:
        return "No results yet. Send /scan to start a scan."
    return scan_view_text(r)


def scan_view_text(r):
    """Format a scan view for the bot and automatic Telegram alerts."""
    tf = r.get("timeframe", "4h")
    out = [f"{r['status']}: {r['message']}", f"Scanned: {when(r['scanned_at'])} ({tf} candles)"]
    if r["status"] == "DATA ERROR":
        return "\n".join(out + ["Don't use any earlier signal."])
    if r["coins"] and not r["usable"]:
        out.append("\nRESEARCH ONLY: these coins aren't trade signals, so don't trade them.")
    for x in r["coins"]:
        out.append(f"\n#{x['rank']} {x['symbol']} {x['side']}\n{x['label']}\n{verdict_text(x)}")
        if x["kind"] == "watch":
            out.append(f"Needs a {tf} close {'above' if x['side'] == 'LONG' else 'below'} {x['entry']:g}, "
                       "plus every other rule. The prices below are estimates.")
        average = "none" if x["backtest_average"] is None else f"{x['backtest_average']:+.2f} USDT"
        score = "none yet" if x["score"] is None else f"{x['score']}/100"
        out.append(f"Starting price (entry) {x['entry']:g} | Stop-loss {x['stop']:g} | Target {x['target']:g}\n"
                   f"If target is hit: +{x['target_profit']:.2f} USDT | If stop is hit: -{x['planned_loss']:.2f} USDT\n"
                   f"Strategy's backtest average: {average} per trade\nRanking score: {score}")
        if x["number_problems"]:
            out.append("NUMBER CHECK PROBLEM: " + "; ".join(x["number_problems"]))
        if x["news"]:
            rating = x["news"]["news_rating"]
            out.append(f"Gemini news: {x['news']['verdict']}" + ("" if rating is None else f", news rating {rating}/100")
                       + f"\n{x['news']['reason'][:300]}")
    if r["review_error"] and r["coins"]:
        out.append("\nGemini review: " + r["review_error"][:200])
    if r.get("opinion_error") and r["coins"]:
        out.append("\nGemini candle opinion unavailable: " + r["opinion_error"][:200])
    if r["coins"]:
        out.append("\nProfit and loss don't include funding or price gaps. Scores and ratings aren't chances "
                   "of winning.")
    t = state.timing(timeframe=tf)
    if t["too_old"]:
        out.append(f"\nSignals from the last {tf} candle are too old to use. The next candle closes at "
                   f"{when(t['next_close'])}. Scan soon after that.")
    return "\n".join(out)


SIDE = {"LONG": "🟢 LONG", "SHORT": "🔴 SHORT"}
OPINION = {"AGREE": "Gemini agrees 👍", "DISAGREE": "Gemini disagrees 👎", "UNSURE": "Gemini is unsure 🤔"}


def short_label(x):
    """The same short labels as the dashboard (web/app.js coinLabel)."""
    if x.get("kind") == "watch":
        return "Watch: no signal yet"
    if x.get("kind") == "similar":
        return "Moves closely with a higher-ranked coin"
    return "Best setup" if x["rank"] == 1 else "Setup"


def coin_block(x, tf):
    """One coin, laid out like its dashboard card."""
    out = [f"{x['rank']} · {x['symbol']} · {short_label(x)}", SIDE.get(x["side"], x["side"])]
    if x.get("kind") == "watch":
        out.append(f"Waiting for a {tf} close {'above' if x['side'] == 'LONG' else 'below'} {x['entry']:g}")
    out += [f"Stop {x['stop']:g} (-{x['planned_loss']:.2f})",
            f"Entry {x['entry']:g}",
            f"🎯 Target {x['target']:g} (+{x['target_profit']:.2f})"]
    if x.get("number_problems"):
        out.append("⚠ Number check problem: " + "; ".join(x["number_problems"]))
    news = x.get("news")
    if news and news.get("verdict") in ("CAUTION", "AVOID"):
        out.append(f"⚠ News: {news['verdict']}")
    if x.get("opinion"):
        o = x["opinion"]["opinion"]
        out.append(OPINION.get(o, f"Gemini: {o}"))
    v = x["verdict"]
    out.append("Checks: not available" if v.get("passed") is None
               else f"Checks: {v['passed']} of {v['total']} passed")
    if v.get("recommended"):
        out.append("✅ Recommended (paper trading only)")
    return "\n".join(out)


def compact_scan_text(r):
    """Short scan result for automatic alerts: the top coins, like the dashboard cards."""
    tf = r.get("timeframe", "4h")
    scanned = f"🧿 Future Scanner\n{when(r['scanned_at'])} ({tf} candles)"
    if r["status"] == "DATA ERROR":
        return "\n".join([r["message"], scanned, "Don't use any earlier signal."])
    if not r["coins"]:
        return "\n".join([r["message"], scanned])
    warning = [] if r["usable"] else [
        "⚠ RESEARCH ONLY: the strategy is NOT approved, so these aren't trade signals. Don't use real money."]
    out = [scanned] + warning + [coin_block(x, tf) for x in r["coins"]]
    return "\n\n".join(out)


def backtest_text():
    b = state.backtest_view()
    if b is None:
        return "No backtest results yet."
    approved, _, reason = state.scan.load_verdict()
    m, checks = b["walk_forward"], b["checks"]
    return "\n".join([
        "APPROVED for paper trading only" if approved else f"NOT APPROVED: {reason}",
        f"\nPast win rate: {m['win_rate']:.1%} of {m['trades']} trades (not the chance the next trade wins)",
        f"Return after costs: {m['return']:+.2%}", f"Profit factor: {m['profit_factor']:.2f}",
        f"Biggest drop: {m['max_drawdown']:.1%}", f"Checks passed: {sum(checks.values())} of {len(checks)}",
        *(f"FAILED: {name}" for name, ok in checks.items() if not ok)])


def paper_text():
    out = []
    for p in state.paper_view():
        out.append(p["title"])
        if not p["started"]:
            out.append("Not started yet.\n")
            continue
        avg = "none yet" if p["avg_r"] is None else f"{p['avg_r']:.3f} R"
        out.append(f"Balance: {p['equity']:,.2f} USDT ({p['change']:+.2%}) | Closed trades: {p['closed_count']} "
                   f"| Average: {avg}")
        t = p["open"]
        out.append((f"Open: {t['side']} {t['symbol']}, entry {t['entry']:g}, stop {t['stop']:g}, "
                    f"target {t['target']:g}" if t else "No open trade.") + "\n")
    return "\n".join(out)


class Bot:
    def __init__(self, api, job=None):
        self.api, self.job = api, job or ScanJob()
        self.owner = (state.read(self.owner_file()) or {}).get("user_id")
        self.code = None if self.owner else secrets.token_hex(4)
        self.tries = 0
        self.waiting = False  # a scan was started here and its result hasn't been sent yet

    @staticmethod
    def owner_file():
        return C.RESULTS / "telegram_owner.json"

    def pair(self, user, text):
        """The first person to send the code shown on this PC becomes the owner."""
        parts = text.split()
        if len(parts) != 2 or parts[0] != "/start":
            return
        if hmac.compare_digest(parts[1].encode(), self.code.encode()):
            write_json(self.owner_file(), {"user_id": user})
            self.owner, self.code = user, None
            print("Paired. The bot will now reply only to you.", flush=True)
            self.api.send(user, "You're connected.\n\n" + HELP)
            return
        self.tries += 1
        if self.tries >= MAX_PAIRING_TRIES:
            raise SetupError("Too many wrong pairing codes. Restart the bot to get a new code.")

    def start_scan(self):
        if self.job.running() or is_busy():
            return "Another scan or data update is already running. Try again soon."
        if not self.job.start():
            return "A scan is already running."
        self.waiting = True
        return "Scan started. It usually takes a few minutes, and I'll send the result here."

    def status(self):
        if self.job.running() or is_busy():
            return "A scan or data update is running, so older results are hidden. Try again soon."
        if self.job.failure():
            return "The last scan didn't finish. Don't use any older signal. Send /scan to try again."
        return scan_text()

    def handle(self, message):
        sender, chat = message.get("from", {}).get("id"), message.get("chat", {})
        text = (message.get("text") or "").strip()
        # Private chats only: in a group, other people could see the replies.
        if not sender or chat.get("type") != "private" or chat.get("id") != sender or not text:
            return
        if time.time() - message.get("date", 0) > MAX_COMMAND_AGE_S:
            return
        if self.owner is None:
            self.pair(sender, text)
            return
        if sender != self.owner:
            return
        command = text.split()[0].split("@")[0].lower()
        actions = {"/scan": self.start_scan, "/status": self.status,
                   "/backtest": backtest_text, "/paper": paper_text}
        self.api.send(self.owner, actions.get(command, lambda: HELP)())

    def finish_scan(self):
        """Send the result once the scan ends. If sending fails, try again next time."""
        if self.waiting and not self.job.running():
            self.api.send(self.owner, self.status())
            self.waiting = False

    def run(self):
        offset = None
        while True:
            try:
                self.finish_scan()
                wait = 3 if self.waiting else 50
                body = {"timeout": wait, "allowed_updates": ["message"]}
                if offset is not None:
                    body["offset"] = offset
                for update in self.api.call("getUpdates", read_timeout=wait + 15, **body):
                    offset = update["update_id"] + 1  # move on first, so a bad message can't repeat forever
                    if "message" in update:
                        self.handle(update["message"])
            except TelegramError as e:
                print("Telegram problem, will retry:", e, flush=True)
                time.sleep(5)


def main():
    token = setting("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("Telegram isn't set up yet. See the Telegram section in GUIDE.md.")
    api = Api(token)
    try:
        while True:
            try:
                name = api.call("getMe")["username"]
                break
            except TelegramError as e:
                print("Can't reach Telegram, will retry:", e, flush=True)
                time.sleep(10)
        bot = Bot(api)
        print(f"Connected to @{name}. Keep this window open. Press Ctrl+C to stop.", flush=True)
        if bot.code:
            print(f"\nTo pair it, open @{name} in Telegram and send this message:\n\n    /start {bot.code}\n\n"
                  "Don't share this code.", flush=True)
        bot.run()
    except SetupError as e:
        raise SystemExit(str(e)) from None


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped.")
