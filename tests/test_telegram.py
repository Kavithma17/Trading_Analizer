"""Tests for shared result safety and the Telegram bot. These never contact Telegram."""
import json
import time

import pytest

from analyzer import config as C
from analyzer import review, scan, state, telegram

COIN = {"symbol": "XUSDT", "side": "LONG", "entry": 100.0, "stop": 95.0, "target": 110.0,
        "qty": 9.6, "planned_loss": 50.0, "score": 60.0}
WATCH = {**COIN, "symbol": "WUSDT", "kind": "watch", "score": None, "distance_pct": 0.01}
BAR = 1_800_000_000_000 // C.BAR_MS * C.BAR_MS
MINUTE = 60_000


@pytest.fixture(autouse=True)
def safe_files(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "RESULTS", tmp_path)
    monkeypatch.setattr(C, "DATA", tmp_path)
    monkeypatch.setattr(scan, "LATEST", tmp_path / "scan.json")
    monkeypatch.setattr(review, "REVIEW", tmp_path / "review.json")
    monkeypatch.setattr(review, "LOG", tmp_path / "log.jsonl")
    monkeypatch.setattr(state, "VERDICT", tmp_path / "verdict.json")
    monkeypatch.setattr(scan, "load_verdict", lambda timeframe="4h": (True, {}, "ok"))


def save_scan(**changes):
    s = {"status": "LONG", "message": "Best setup", "approved": True, "fresh": True, "bar_close": BAR,
         "scanned_at": BAR + MINUTE, "shortlist": [COIN]}
    scan.LATEST.write_text(json.dumps({**s, **changes}))


def test_signal_is_usable_only_while_fresh_and_approved(monkeypatch):
    save_scan()
    assert state.scan_view(BAR + 5 * MINUTE)["usable"]
    for now in (BAR + 31 * MINUTE, BAR - MINUTE):  # expired, or this PC's clock is wrong
        v = state.scan_view(now)
        assert v["status"] == "NO TRADE" and not v["usable"]
    save_scan(approved=False)
    assert state.scan_view(BAR + 5 * MINUTE)["status"] == "NO TRADE"
    save_scan()
    monkeypatch.setattr(scan, "load_verdict", lambda timeframe="4h": (False, {}, "failed"))
    assert state.scan_view(BAR + 5 * MINUTE)["status"] == "NO TRADE"


def test_old_review_is_not_shown_with_a_new_scan():
    save_scan()
    review.REVIEW.write_text(json.dumps({"scanned_at": 1, "reviews": {"XUSDT": {}}, "number_problems": {}}))
    v = state.scan_view(BAR)
    assert not v["reviewed"] and v["coins"][0]["news"] is None


def test_telegram_labels_expired_and_failed_results():
    save_scan()  # BAR isn't the current candle, so this signal can't be used
    text = telegram.scan_text()
    assert text.startswith("NO TRADE") and "RESEARCH ONLY" in text and "BEST" not in text
    save_scan(status="DATA ERROR", shortlist=[])
    assert "Don't use any earlier signal" in telegram.scan_text()


def test_telegram_scan_shows_three_coins_prices_profit_and_gemini(monkeypatch):
    coins = []
    for rank in range(1, 4):
        coins.append({
            "rank": rank, "symbol": f"X{rank}USDT", "side": "LONG", "kind": "setup",
            "label": "Best setup (paper trading only)", "verdict": {"result": "RECOMMENDED",
            "summary": "3 of 3 checks passed", "recommended": True, "why": ""},
            "opinion": {"opinion": "AGREE", "reason": "Closed candles support the direction."},
            "entry": 100.0, "stop": 95.0, "target": 110.0, "target_profit": 90.0,
            "planned_loss": 50.0, "backtest_average": 5.0, "score": 60.0,
            "number_problems": [], "news": {"verdict": "SUPPORTS", "news_rating": 70, "reason": "Recent news."},
        })
    monkeypatch.setattr(telegram.state, "scan_view", lambda: {
        "status": "LONG", "message": "Best setup", "scanned_at": BAR, "timeframe": "4h",
        "usable": True, "coins": coins, "review_error": None, "opinion_error": None,
    })
    monkeypatch.setattr(telegram.state, "timing", lambda timeframe: {"too_old": False})

    text = telegram.scan_text()
    assert all(f"#{rank} X{rank}USDT" in text for rank in range(1, 4))
    assert "Starting price (entry) 100 | Stop-loss 95 | Target 110" in text
    assert "If target is hit: +90.00 USDT | If stop is hit: -50.00 USDT" in text
    assert "Gemini candle opinion: AGREE" in text and "Gemini news: SUPPORTS" in text


class FakeApi:
    def __init__(self):
        self.sent, self.broken = [], False

    def send(self, chat_id, text):
        if self.broken:
            raise telegram.TelegramError("offline")
        self.sent.append((chat_id, text))


class FakeJob:
    def __init__(self):
        self.active, self.starts = False, 0

    def running(self):
        return self.active

    def start(self):
        self.active, self.starts = True, self.starts + 1
        return True

    def failure(self):
        return None


def msg(text, user=7, **changes):
    return {"from": {"id": user}, "chat": {"id": user, "type": "private"}, "date": time.time(),
            "text": text, **changes}


def make_bot(owner=7):
    if owner:
        telegram.Bot.owner_file().write_text(json.dumps({"user_id": owner}))
    return telegram.Bot(FakeApi(), FakeJob())


def test_pairing_needs_the_code_and_is_remembered():
    bot = make_bot(owner=None)
    bot.handle(msg("/scan"))
    bot.handle(msg("/start wrong"))
    bot.handle(msg("/start é"))  # unusual text must not crash the bot
    assert bot.owner is None and bot.api.sent == [] and bot.job.starts == 0
    bot.handle(msg("/start " + bot.code))
    assert bot.owner == 7 and bot.code is None
    assert make_bot(owner=None).owner == 7


def test_too_many_wrong_codes_stops_the_bot():
    bot = make_bot(owner=None)
    with pytest.raises(telegram.SetupError):
        for _ in range(telegram.MAX_PAIRING_TRIES):
            bot.handle(msg("/start wrong"))


@pytest.mark.parametrize("message", [
    msg("/scan", user=8),                                                  # someone else
    msg("/scan", chat={"id": -5, "type": "group"}),                        # a group chat
    msg("/scan", date=time.time() - telegram.MAX_COMMAND_AGE_S - 60),      # an old command
    {"chat": {"id": 7, "type": "private"}, "date": time.time(), "text": "/scan"},
])
def test_unsafe_messages_are_ignored(message):
    bot = make_bot()
    bot.handle(message)
    assert bot.api.sent == [] and bot.job.starts == 0


def test_scan_starts_once_and_result_is_sent_again_if_sending_fails():
    bot = make_bot()
    bot.handle(msg("/scan"))
    bot.handle(msg("/scan@my_bot"))
    assert bot.job.starts == 1 and "already running" in bot.api.sent[-1][1]
    bot.handle(msg("/status"))
    assert "older results are hidden" in bot.api.sent[-1][1]
    bot.finish_scan()
    assert bot.waiting
    bot.job.active, bot.api.broken = False, True
    with pytest.raises(telegram.TelegramError):
        bot.finish_scan()
    assert bot.waiting
    bot.api.broken = False
    bot.finish_scan()
    assert not bot.waiting and "No results yet" in bot.api.sent[-1][1]


def test_all_commands_work_without_results():
    bot = make_bot()
    for command in ("/status", "/backtest", "/paper", "/help", "hello"):
        bot.handle(msg(command))
    assert len(bot.api.sent) == 5 and all(user == 7 for user, _ in bot.api.sent)


def test_token_never_appears_in_errors(monkeypatch):
    def fail(url, **kwargs):
        raise telegram.requests.ConnectionError(f"could not reach {url}")
    monkeypatch.setattr(telegram.requests, "post", fail)
    with pytest.raises(telegram.TelegramError) as e:
        telegram.Api("123:SECRET").call("getMe")
    assert "SECRET" not in str(e.value) and e.value.__suppress_context__


def test_extra_coins_are_never_tradeable_and_profit_includes_costs():
    save_scan(extras=[{**COIN, "symbol": "SUSDT", "kind": "similar"}, WATCH, {**WATCH, "symbol": "FOURTH"}])
    state.VERDICT.write_text(json.dumps({"walk_forward": {"avg_r": -0.1}}))
    v = state.scan_view(BAR + 5 * MINUTE)
    assert [(c["rank"], c["symbol"], c["tradeable"]) for c in v["coins"]] == [
        (1, "XUSDT", True), (2, "SUSDT", False), (3, "WUSDT", False)]
    assert v["coins"][0]["target_profit"] == pytest.approx(96 - 960 * state.S.round_trip_cost())
    assert v["coins"][0]["backtest_average"] == pytest.approx(-5.0)
    save_scan(status="NO TRADE", shortlist=[], extras=[WATCH])
    text = telegram.scan_text()
    assert "Watch only: no signal yet" in text and "Needs a 4h close above 100" in text
    assert "Best setup (paper trading only)" not in text


def test_history_groups_repeat_scans_and_ignores_watch_coins_and_damaged_lines():
    def result(minute, **changes):
        return {"status": "NO TRADE", "bar_close": BAR, "scanned_at": BAR + minute * MINUTE,
                "shortlist": [COIN], "extras": [WATCH], **changes}
    assert state.history_view() == []
    scan.save_history(result(1))
    scan.save_history(result(9, shortlist=[{**COIN, "entry": 101.0}],
                             extras=[{**COIN, "symbol": "SUSDT", "kind": "similar"}]))
    scan.save_history(result(12, shortlist=[], extras=[WATCH]))
    with open(scan.history_file(), "a") as fh:
        fh.write('[]\n{"symbol": "CUT')
    save_scan(scanned_at=BAR + 9 * MINUTE)
    rows = state.history_view()
    assert [x["symbol"] for x in rows] == ["SUSDT", "XUSDT"]
    x = rows[1]
    assert (x["first_seen"], x["last_seen"], x["times_seen"]) == (BAR + MINUTE, BAR + 9 * MINUTE, 2)
    assert x["entry"] == 100.0 and x["in_latest"] and not x["approved"]


def test_only_approved_results_are_saved_as_approved():
    scan.save_history({"status": "LONG", "bar_close": BAR, "scanned_at": BAR, "shortlist": [COIN],
                       "extras": [{**COIN, "symbol": "SUSDT", "kind": "similar"}]})
    assert {x["symbol"]: x["approved"] for x in state.history_view()} == {"XUSDT": True, "SUSDT": False}


def test_history_problem_never_stops_a_scan(monkeypatch, tmp_path):
    monkeypatch.setattr(scan, "history_file", lambda: tmp_path)  # a folder can't be opened as a file
    scan.save_history({"status": "NO TRADE", "bar_close": BAR, "scanned_at": BAR, "shortlist": [COIN]})
    scan.save_history({"status": "DATA ERROR", "shortlist": []})
