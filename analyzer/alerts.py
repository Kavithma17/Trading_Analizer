"""Repeat scans automatically, and send phone alerts through ntfy (https://ntfy.sh) and Telegram.

The dashboard runs this in the background. Nothing scans on its own until you press the
scan button. After that, it scans the same timeframe again a minute after each of its
candles closes. When a fresh scan finds a coin that passed every rule, it sends one
notification to the ntfy topic (NTFY_TOPIC) and to each paired Telegram chat
(ALERT_BOT_TOKEN, ALERT_TELEGRAM_CHATS), all saved in .env. It never sends twice for the
same scan, and it can't place orders.

python -m analyzer.alerts --setup      Make a private ntfy topic name and save it in .env
python -m analyzer.alerts --telegram   Pair a friend's Telegram with an alert bot
python -m analyzer.alerts --unpair     Stop sending Telegram alerts to everyone
python -m analyzer.alerts --test       Send a test alert everywhere

Anyone who knows the topic name can read the alerts, so it's random and never logged.
People on Telegram can only receive alerts: the bot ignores their messages after pairing.
"""
import argparse
import getpass
import secrets
import threading
import time

import requests

from . import config as C
from . import state
from .data import write_json
from .lock import is_busy
from .review import setting
from .scan import age_limit_min
from .telegram import Api, SetupError, TelegramError, compact_scan_text

SERVER = "https://ntfy.sh"
START_AFTER_MS = 60_000  # give Binance a minute to finish the candle
CHECK_EVERY_S = 30


class AlertError(RuntimeError):
    """The notification couldn't be sent. The message never contains the topic name."""


def topic():
    return setting("NTFY_TOPIC")


def send(title, text):
    """Send one notification. Raises AlertError if it fails."""
    name = topic()
    if not name:
        raise AlertError("NTFY_TOPIC isn't set in .env")
    try:
        r = requests.post(f"{setting('NTFY_SERVER') or SERVER}/{name}", data=text.encode("utf-8"),
                          headers={"Title": title, "Priority": "high"}, timeout=20)
    except requests.RequestException as e:
        raise AlertError(f"couldn't reach ntfy ({type(e).__name__})") from None
    if r.status_code != 200:
        raise AlertError(f"ntfy refused the alert (HTTP {r.status_code})")


def set_env(name, value):
    """Save NAME=value in .env, replacing an old value. An empty value removes it."""
    env = C.ROOT / ".env"
    lines = env.read_text(encoding="utf-8-sig").splitlines() if env.exists() else []
    lines = [x for x in lines if x.partition("=")[0].strip() != name]
    if value:
        lines.append(f"{name}={value}")
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")


def bot_token():
    return setting("ALERT_BOT_TOKEN")


def telegram_chats():
    return [int(x) for x in (setting("ALERT_TELEGRAM_CHATS") or "").split(",") if x.strip().lstrip("-").isdigit()]


def send_telegram(chat_id, title, text):
    """Send to one chat. With no title, only the text is sent (the short scan result)."""
    try:
        Api(bot_token()).send(chat_id, f"{title}\n\n{text}" if title else text)
    except SetupError as e:
        raise AlertError(f"Telegram: {e}") from None
    except TelegramError as e:
        if "403" in str(e):
            print(f"A Telegram chat blocked the alert bot, skipped it ({chat_id})", flush=True)
            return
        raise AlertError(f"Telegram: {e}") from None


class Notifier:
    """Sends each alert to ntfy and every Telegram chat. After a failure, only the
    places that didn't get it are tried again, so nobody gets the same alert twice."""

    def __init__(self, ntfy=None, chats=()):
        self.places = (["ntfy"] if ntfy else []) + list(chats)
        self.message, self.done = None, set()

    def __bool__(self):
        return bool(self.places)

    def __call__(self, title, text):
        if (title, text) != self.message:
            self.message, self.done = (title, text), set()
        problems = []
        for place in self.places:
            if place in self.done:
                continue
            try:
                send(title, text) if place == "ntfy" else send_telegram(place, title, text)
                self.done.add(place)
            except AlertError as e:
                problems.append(str(e))
        if problems:
            raise AlertError("; ".join(problems))


def make_notifier(telegram=True):
    chats = telegram_chats() if telegram and bot_token() else []
    return Notifier(ntfy=topic(), chats=chats) or None


def alert_text(view, now_ms=None):
    """(title, text) for coins that passed every rule on a candle that is still fresh NOW, else None.

    Watch-only coins, similar coins, old signals and failed scans never send an alert.
    """
    if not view or view["status"] == "DATA ERROR" or not view.get("fresh") or not view.get("bar_close"):
        return None
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    tf = view.get("timeframe", C.DEFAULT_TIMEFRAME)
    # Checked again here, because the Gemini review or a failed send can take many minutes.
    if not 0 <= now_ms - view["bar_close"] <= age_limit_min(tf) * 60_000:
        return None
    setups = [c for c in view["coins"] if c["kind"] == "setup"]
    if not setups:
        return None
    title = f"{len(setups)} coin{'s' if len(setups) > 1 else ''} passed every rule ({tf})"
    return title, compact_scan_text({**view, "coins": setups})


def send_telegram_scan_result(view):
    """Send fresh setups to every configured Telegram chat. Returns False if there are none."""
    found = alert_text(view)
    if found is None:
        print("No Telegram alert: no fresh coin passed every rule.", flush=True)
        return False
    if not bot_token():
        raise AlertError("ALERT_BOT_TOKEN is not configured")
    chats = telegram_chats()
    if not chats:
        raise AlertError("ALERT_TELEGRAM_CHATS is not configured")
    _, text = found
    for chat_id in chats:
        send_telegram(chat_id, None, text)  # just the coins: no status title
    return True


class AutoScan:
    """Repeats the timeframe you last scanned after each of its candles, and sends alerts."""

    def __init__(self, job, notify=None):
        self.job, self.notify = job, notify
        self.timeframe, self.scanned_bar, self.next_scan = None, 0, None  # off until you scan
        # Don't send alerts for results from before the dashboard started.
        self.alerted = (state.read(C.RESULTS / "latest_scan.json") or {}).get("scanned_at")

    @staticmethod
    def file():
        return C.RESULTS / "auto_scan.json"

    def save(self):
        try:
            write_json(self.file(), {"timeframe": self.timeframe, "alerted": self.alerted})
        except OSError:
            pass

    def follow(self, timeframe, now_ms=None):
        """You pressed scan: repeat this timeframe after each of its candles closes."""
        now_ms = time.time() * 1000 if now_ms is None else now_ms
        bar_ms = C.TIMEFRAMES[timeframe]
        self.timeframe, self.scanned_bar = timeframe, int(now_ms // bar_ms * bar_ms)
        self.next_scan = self.scanned_bar + bar_ms + START_AFTER_MS
        self.save()

    def maybe_scan(self, now_ms):
        """A minute after each candle of the chosen timeframe closes, unless a scan is running."""
        if self.timeframe is None:
            return False
        bar_ms = C.TIMEFRAMES[self.timeframe]
        bar = int(now_ms // bar_ms * bar_ms)
        if bar <= self.scanned_bar or now_ms - bar < START_AFTER_MS:
            return False
        if self.job.running() or is_busy():
            return False  # try again soon. If file 3 is scanning, its result still gets an alert
        if not self.job.start(self.timeframe):
            return False
        self.scanned_bar, self.next_scan = bar, bar + bar_ms + START_AFTER_MS
        return True

    def maybe_alert(self, now_ms):
        """Send one alert for the latest scan if a fresh one found a coin."""
        if self.job.running() or self.job.failure():
            return False
        view = state.scan_view(now_ms)
        if not view or view["scanned_at"] == self.alerted:
            return False
        found = alert_text(view)
        if found and self.notify:
            self.notify(*found)  # if this fails, the same scan is tried again next time
        self.alerted = view["scanned_at"]
        self.save()
        return bool(found and self.notify)

    def step(self, now_ms=None):
        now_ms = time.time() * 1000 if now_ms is None else now_ms
        self.maybe_scan(now_ms)
        self.maybe_alert(now_ms)

    def run_forever(self):
        while True:
            try:
                self.step()
            except AlertError as e:
                print("Phone alert not sent, will retry:", e, flush=True)
            except Exception as e:  # this must never stop the dashboard
                print(f"Automatic scan problem, will retry ({type(e).__name__})", flush=True)
            time.sleep(CHECK_EVERY_S)


def start_in_background(job):
    # No Telegram here: every scan that should reach Telegram sends its own short message
    # (--telegram-alert: the dashboard's scans and the scheduled 4h scan). Sending here as well would
    # repeat every result. ntfy alerts still work.
    auto = AutoScan(job, notify=make_notifier(telegram=False))
    threading.Thread(target=auto.run_forever, daemon=True, name="auto-scan").start()
    return auto


def setup():
    if topic():
        print("Phone alerts are already set up (NTFY_TOPIC is in .env).")
        return
    name = "scanner-" + secrets.token_hex(8)
    set_env("NTFY_TOPIC", name)
    print("Saved a private topic name in .env.\n\nIn the ntfy app on your phone, tap + and subscribe to "
          f"this topic:\n\n    {name}\n\nDon't share it: anyone who knows it can read your alerts.")


def pair_telegram(wait_s=600):
    """Pair one friend's Telegram chat with the alert bot. Run it again to add more people."""
    token = bot_token()
    if not token:
        print("Your friend makes the bot: in Telegram, open @BotFather, send /newbot, choose a name,\n"
              "and send you the token it gives (it looks like 123456789:ABC...).\n")
        token = getpass.getpass("Paste the bot token here (it stays hidden), then press Enter: ").strip()
    api = Api(token)
    try:
        me = api.call("getMe")
    except (SetupError, TelegramError) as e:
        raise SystemExit(f"That bot token didn't work: {e}")
    set_env("ALERT_BOT_TOKEN", token)
    code = secrets.token_hex(3).upper()
    updates = api.call("getUpdates", offset=-1, timeout=0)  # skip old messages
    offset = updates[-1]["update_id"] + 1 if updates else None
    print(f"\nBot @{me['username']} is ready. Send your friend this link and ask them to tap Start:\n\n"
          f"    https://t.me/{me['username']}?start={code}\n\n"
          f"(Or they can send the bot this message: /start {code})\nWaiting up to {wait_s // 60} minutes...")
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        try:
            updates = api.call("getUpdates", read_timeout=35, offset=offset, timeout=25,
                               allowed_updates=["message"])
        except TelegramError:
            time.sleep(3)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            msg = u.get("message") or {}
            chat = msg.get("chat", {})
            if chat.get("type") != "private":
                continue
            if (msg.get("text") or "").strip() != f"/start {code}":
                api.send(chat["id"], "Ask the person running the scanner for a pairing link.")
                continue
            chats = sorted(set(telegram_chats()) | {chat["id"]})
            set_env("ALERT_TELEGRAM_CHATS", ",".join(map(str, chats)))
            api.send(chat["id"], "Paired. You'll get Futures Scanner alerts here when a scan finds a coin that "
                                 "passed every rule.\n\nThese come from a paper-trading research tool. The strategy "
                                 "is NOT approved: in testing it lost slightly after costs. Don't trade real money on them.")
            api.call("getUpdates", offset=offset, timeout=0)  # mark the messages as read
            name = chat.get("first_name") or "your friend"
            print(f"\nPaired with {name}. Restart the scanner (Stop, then start the icon) to turn it on.")
            return True
    print("\nNobody paired in time. Run this again for a new link.")
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--setup", action="store_true", help="make a private topic name and save it in .env")
    ap.add_argument("--telegram", action="store_true", help="pair a friend's Telegram with the alert bot")
    ap.add_argument("--unpair", action="store_true", help="stop sending Telegram alerts to everyone")
    ap.add_argument("--test", action="store_true", help="send a test alert everywhere")
    args = ap.parse_args()
    if args.setup:
        setup()
    if args.telegram:
        pair_telegram()
    if args.unpair:
        set_env("ALERT_TELEGRAM_CHATS", "")
        print("Telegram alerts are off for everyone. Restart the scanner to apply it.")
    if args.test:
        notify = make_notifier()
        if not notify:
            raise SystemExit("No alerts are set up yet. See GUIDE.md.")
        try:
            notify("Futures Scanner test", "If you can see this, alerts are working.")
            print("Test alert sent.")
        except AlertError as e:
            raise SystemExit(f"Test alert failed: {e}")
    if not (args.setup or args.telegram or args.unpair or args.test):
        ap.print_help()


if __name__ == "__main__":
    main()
