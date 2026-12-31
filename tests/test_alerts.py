"""Tests for automatic scans and phone alerts. These never contact ntfy or Binance."""
import pytest

from analyzer import alerts
from analyzer import config as C

BAR = 1_800_000_000_000 // C.BAR_MS * C.BAR_MS
COIN = {"symbol": "XUSDT", "side": "LONG", "entry": 100.0, "stop": 95.0, "target": 110.0, "kind": "setup"}


class FakeJob:
    def __init__(self):
        self.active, self.starts, self.timeframes = False, 0, []

    def running(self):
        return self.active

    def start(self, timeframe="4h"):
        self.starts += 1
        self.timeframes.append(timeframe)
        return True

    def failure(self):
        return None


def view(scanned_at=1, coins=(COIN,), fresh=True, **changes):
    rows = []
    for rank, coin in enumerate(coins, 1):
        kind = coin.get("kind", "setup")
        rows.append({
            **coin, "rank": rank, "label": "Watch only: no signal yet" if kind == "watch" else "Research only, not a trade",
            "verdict": {"result": "NOT RECOMMENDED", "summary": "Not checked", "recommended": False,
                        "why": "This is a test result"},
            "target_profit": coin.get("target_profit", 90.0), "planned_loss": coin.get("planned_loss", 50.0),
            "backtest_average": None, "score": coin.get("score"), "number_problems": [],
            "news": coin.get("news"), "opinion": coin.get("opinion"),
        })
    return {"status": "NO TRADE", "message": "No coin passed every rule", "usable": False,
            "scanned_at": scanned_at, "bar_close": BAR, "timeframe": "4h", "coins": rows, "fresh": fresh,
            "review_error": None, "opinion_error": None, **changes}


@pytest.fixture
def auto(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "RESULTS", tmp_path)
    monkeypatch.setattr(alerts, "is_busy", lambda: False)
    sent = []
    a = alerts.AutoScan(FakeJob(), notify=lambda title, text: sent.append((title, text)))
    a.sent = sent
    return a


def test_only_fresh_coins_that_passed_every_rule_send_an_alert():
    title, text = alerts.alert_text(view(), BAR + 60_000)
    assert title == "1 coin passed every rule (4h)"
    assert "1 · XUSDT · Best setup" in text and "🟢 LONG" in text and "Entry 100" in text
    assert "RESEARCH ONLY" in text and "NOT approved" in text
    assert "RESEARCH ONLY" not in alerts.alert_text(view(usable=True), BAR + 60_000)[1]
    watch, similar = {**COIN, "symbol": "WUSDT", "kind": "watch"}, {**COIN, "symbol": "SUSDT", "kind": "similar"}
    text = alerts.alert_text(view(coins=[COIN, watch, similar]), BAR + 60_000)[1]
    assert "XUSDT" in text and "WUSDT" not in text and "SUSDT" not in text
    for nothing in (None, view(coins=[]), view(coins=[watch]), view(fresh=False), view(status="DATA ERROR")):
        assert alerts.alert_text(nothing, BAR + 60_000) is None
    assert alerts.alert_text(view(), BAR + 31 * 60_000) is None   # went out of date before sending
    assert alerts.alert_text(view(timeframe="15m"), BAR + 16 * 60_000) is None


def test_no_telegram_message_without_a_setup(monkeypatch):
    monkeypatch.setattr(alerts, "send_telegram", lambda *a: pytest.fail("sent"))
    assert alerts.send_telegram_scan_result(view(coins=[])) is False


def test_alert_includes_trade_numbers_and_gemini_for_top_three():
    coins = [
        {**COIN, "rank": rank, "symbol": f"X{rank}USDT", "target_profit": 90.0, "planned_loss": 50.0,
         "opinion": {"opinion": "AGREE", "reason": "Closed candles support it."},
         "news": {"verdict": "SUPPORTS", "news_rating": 70, "reason": "Recent headlines support it."}}
        for rank in range(1, 4)
    ]
    title, text = alerts.alert_text(view(coins=coins), BAR + 60_000)
    assert title == "3 coins passed every rule (4h)"
    assert all(f"{rank} · X{rank}USDT · " in text for rank in range(1, 4))
    assert "Stop 95 (-50.00)\nEntry 100\n🎯 Target 110 (+90.00)" in text
    assert "Gemini agrees" in text and "Checks: not available" in text
    # Short format: no Gemini explanations, no supportive news text
    assert "Closed candles support it." not in text and "Recent headlines support it." not in text


def test_send_telegram_scan_result_sends_to_every_configured_chat(monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "alert_text", lambda result: ("Futures Scanner: NO TRADE (4h)", "scan text"))
    monkeypatch.setattr(alerts, "bot_token", lambda: "configured")
    monkeypatch.setattr(alerts, "telegram_chats", lambda: [11, 22])
    monkeypatch.setattr(alerts, "send_telegram", lambda chat, title, text: sent.append((chat, title, text)))

    alerts.send_telegram_scan_result({"status": "NO TRADE"})

    # Only the coins go to Telegram: no status title
    assert sent == [(11, None, "scan text"), (22, None, "scan text")]


def test_send_telegram_scan_result_requires_a_paired_chat(monkeypatch):
    monkeypatch.setattr(alerts, "alert_text", lambda result: ("title", "text"))
    monkeypatch.setattr(alerts, "bot_token", lambda: "configured")
    monkeypatch.setattr(alerts, "telegram_chats", lambda: [])
    with pytest.raises(alerts.AlertError, match="ALERT_TELEGRAM_CHATS"):
        alerts.send_telegram_scan_result({"status": "NO TRADE"})


def test_nothing_scans_until_you_press_scan(auto):
    assert not auto.maybe_scan(BAR + 3_600_000) and auto.job.starts == 0 and auto.next_scan is None


def test_repeats_the_chosen_timeframe_after_each_candle(auto):
    auto.follow("1h", now_ms=BAR + 600_000)               # pressed scan on 1h
    assert not auto.maybe_scan(BAR + 1_200_000)           # not again in the same candle
    assert auto.next_scan == BAR + 3_600_000 + alerts.START_AFTER_MS
    assert not auto.maybe_scan(BAR + 3_600_000 + 10_000)  # wait a minute after the close
    assert auto.maybe_scan(BAR + 3_600_000 + 70_000)
    assert auto.job.timeframes == ["1h"]
    auto.follow("4h", now_ms=BAR + 3_700_000)             # pressed scan on 4h: follow that instead
    assert not auto.maybe_scan(BAR + 2 * 3_600_000 + 70_000)
    assert auto.maybe_scan(BAR + C.BAR_MS + 70_000) and auto.job.timeframes == ["1h", "4h"]


def test_no_scan_while_another_is_running(auto, monkeypatch):
    auto.follow("4h", now_ms=BAR - 1)
    monkeypatch.setattr(alerts, "is_busy", lambda: True)
    assert not auto.maybe_scan(BAR + 70_000) and auto.job.starts == 0
    monkeypatch.setattr(alerts, "is_busy", lambda: False)
    assert auto.maybe_scan(BAR + 80_000)


def test_one_alert_per_scan_and_none_for_no_trade_or_while_scanning(auto, monkeypatch):
    monkeypatch.setattr(alerts.time, "time", lambda: (BAR + 60_000) / 1000)
    shown = {"v": view(scanned_at=5)}
    monkeypatch.setattr(alerts.state, "scan_view", lambda now: shown["v"])
    auto.job.active = True
    assert not auto.maybe_alert(0) and auto.sent == []
    auto.job.active = False
    assert auto.maybe_alert(0) and len(auto.sent) == 1
    assert not auto.maybe_alert(0) and len(auto.sent) == 1   # same scan: no second alert
    shown["v"] = view(scanned_at=6, coins=[])
    assert not auto.maybe_alert(0) and len(auto.sent) == 1   # NO TRADE stays quiet


def test_failed_alert_is_tried_again(auto, monkeypatch):
    monkeypatch.setattr(alerts.time, "time", lambda: (BAR + 60_000) / 1000)
    monkeypatch.setattr(alerts.state, "scan_view", lambda now: view(scanned_at=7))

    def broken(title, text):
        raise alerts.AlertError("offline")
    auto.notify = broken
    with pytest.raises(alerts.AlertError):
        auto.maybe_alert(0)
    auto.notify = lambda title, text: auto.sent.append(title)
    assert auto.maybe_alert(0) and len(auto.sent) == 1


def test_results_from_before_the_start_never_alert(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "RESULTS", tmp_path)
    (tmp_path / "latest_scan.json").write_text('{"scanned_at": 9}')
    monkeypatch.setattr(alerts.state, "scan_view", lambda now: view(scanned_at=9))
    a = alerts.AutoScan(FakeJob(), notify=lambda *x: pytest.fail("old result sent"))
    assert not a.maybe_alert(0)


def test_send_needs_a_topic_and_hides_it(monkeypatch):
    monkeypatch.setattr(alerts, "setting", lambda name: None)
    with pytest.raises(alerts.AlertError, match="NTFY_TOPIC"):
        alerts.send("t", "x")
    monkeypatch.setattr(alerts, "setting", lambda name: "scanner-secret" if name == "NTFY_TOPIC" else None)

    def offline(*a, **k):
        raise alerts.requests.ConnectionError("https://ntfy.sh/scanner-secret")
    monkeypatch.setattr(alerts.requests, "post", offline)
    with pytest.raises(alerts.AlertError) as e:
        alerts.send("t", "x")
    assert "secret" not in str(e.value)


def test_each_place_gets_an_alert_once_even_after_a_failure(monkeypatch):
    got, broken = [], {"chat": True}

    def fake_ntfy(title, text):
        got.append("ntfy")

    def fake_telegram(chat, title, text):
        if broken["chat"]:
            raise alerts.AlertError("offline")
        got.append(chat)
    monkeypatch.setattr(alerts, "send", fake_ntfy)
    monkeypatch.setattr(alerts, "send_telegram", fake_telegram)
    notify = alerts.Notifier(ntfy="topic", chats=[11])
    with pytest.raises(alerts.AlertError):
        notify("t", "x")
    broken["chat"] = False
    notify("t", "x")
    assert got == ["ntfy", 11]          # ntfy wasn't sent twice
    notify("t2", "y")
    assert got == ["ntfy", 11, "ntfy", 11]
    assert not alerts.Notifier()


def test_settings_are_saved_without_touching_others(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "ROOT", tmp_path)
    (tmp_path / ".env").write_text("GEMINI_API_KEY=k\nALERT_TELEGRAM_CHATS=1\n")
    alerts.set_env("ALERT_TELEGRAM_CHATS", "1,22")
    assert (tmp_path / ".env").read_text() == "GEMINI_API_KEY=k\nALERT_TELEGRAM_CHATS=1,22\n"
    monkeypatch.setattr(alerts, "setting", lambda name: "1,22,bad" if name == "ALERT_TELEGRAM_CHATS" else None)
    assert alerts.telegram_chats() == [1, 22]
    alerts.set_env("ALERT_TELEGRAM_CHATS", "")
    assert (tmp_path / ".env").read_text() == "GEMINI_API_KEY=k\n"


def test_pairing_needs_the_right_code(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "ROOT", tmp_path)
    monkeypatch.setattr(alerts.secrets, "token_hex", lambda n: "abc123")
    sent = []

    class FakeApi:
        def __init__(self, token):
            pass

        def call(self, method, **body):
            if method == "getMe":
                return {"username": "friend_bot"}
            if body.get("timeout") == 25:
                return [{"update_id": 5, "message": {"chat": {"id": 7, "type": "private"}, "text": "/start WRONG"}},
                        {"update_id": 6, "message": {"chat": {"id": 9, "type": "private", "first_name": "Sam"},
                                                     "text": "/start ABC123"}}]
            return []

        def send(self, chat, text):
            sent.append(chat)
    monkeypatch.setattr(alerts, "Api", FakeApi)
    monkeypatch.setattr(alerts.getpass, "getpass", lambda prompt: "123:secret")
    assert alerts.pair_telegram(wait_s=5)
    env = (tmp_path / ".env").read_text()
    assert "ALERT_BOT_TOKEN=123:secret" in env and "ALERT_TELEGRAM_CHATS=9" in env
    assert sent == [7, 9]   # the wrong code was told no, and wasn't paired
