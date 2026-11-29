"""Tests for the second check. These use fake replies and never call Gemini."""
import json
import time
from email.utils import formatdate

import pytest

from analyzer import config as C
from analyzer import news, paper, review

SETUP = {"symbol": "XUSDT", "side": "LONG", "entry": 100.0, "stop": 95.0, "target": 110.0, "qty": 9.6,
         "planned_loss": 49.92, "funding_24h": 0.0001, "exit_by": 1000}
SCAN = {"scanned_at": 5, "equity": 10_000.0, "shortlist": [SETUP], "best": SETUP, "status": "LONG"}
HEADLINE = {"id": 1, "source": "S", "title": "T", "summary": "", "link": "https://x", "time": 0}


def reply(**changes):
    row = {"symbol": "XUSDT", "verdict": "CAUTION", "news_rating": 30, "reason": "r", "headline_ids": [1]}
    return json.dumps({"reviews": [{**row, **changes}]})


@pytest.fixture(autouse=True)
def safe_files(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "RESULTS", tmp_path)
    monkeypatch.setattr(C, "ROOT", tmp_path)
    monkeypatch.setattr(review, "REVIEW", tmp_path / "review.json")
    monkeypatch.setattr(review, "LOG", tmp_path / "log.jsonl")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)


def test_number_checks():
    assert review.check_numbers(SETUP, 10_000) == []
    assert review.check_numbers({**SETUP, "stop": 105.0}, 10_000)
    assert review.check_numbers({**SETUP, "side": "SHORT"}, 10_000)
    assert review.check_numbers({**SETUP, "qty": 20.0}, 10_000)
    assert review.check_numbers({**SETUP, "planned_loss": 10.0}, 10_000)


def test_good_reply_and_no_news():
    assert review.parse_reviews(reply(), ["XUSDT"], {1})["XUSDT"]["news_rating"] == 30
    none = review.parse_reviews(reply(headline_ids=[], news_rating=95, verdict="SUPPORTS"), ["XUSDT"], {1})
    assert none["XUSDT"]["verdict"] == "NO NEWS" and none["XUSDT"]["news_rating"] is None


@pytest.mark.parametrize("text", [
    "not json", "[]", '{"reviews": [1]}', '{"reviews": []}', reply(symbol="OTHER"), reply(headline_ids=[99]),
    reply(news_rating=101), reply(news_rating="90"), reply(news_rating=True), reply(verdict="BUY"),
])
def test_bad_replies_are_rejected(text):
    with pytest.raises(review.ReviewError):
        review.parse_reviews(text, ["XUSDT"], {1})


def test_without_key_number_checks_still_run():
    r = review.review_and_save(SCAN)
    assert r["number_problems"] == {"XUSDT": []} and "set up" in r["gemini_error"]
    assert not review.LOG.exists()


def test_key_is_read_from_env_file_with_bom():
    (C.ROOT / ".env").write_text('GEMINI_API_KEY="abc"\n', encoding="utf-8-sig")
    assert review.setting("GEMINI_API_KEY") == "abc"


def test_review_cannot_change_the_scan_and_sends_no_account_data(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-key")
    monkeypatch.setattr(review, "fetch_news", lambda: ([HEADLINE], {}))
    prompts = []
    monkeypatch.setattr(review, "ask_gemini", lambda p, k, m: prompts.append(p) or reply(verdict="AVOID"))
    before = json.dumps(SCAN)
    r = review.review_and_save(SCAN)
    assert r["reviews"]["XUSDT"]["verdict"] == "AVOID" and json.dumps(SCAN) == before
    assert "equity" not in prompts[0] and "planned_loss" not in prompts[0] and "qty" not in prompts[0]
    assert "secret-key" not in prompts[0] + review.REVIEW.read_text() + review.LOG.read_text()


def test_unexpected_error_never_stops_the_scanner(monkeypatch):
    monkeypatch.setattr(review, "review_scan", lambda s: 1 / 0)
    assert "ZeroDivisionError" in review.review_and_save(SCAN)["gemini_error"]


def test_request_format_and_reply_path(monkeypatch):
    class R:
        status_code = 200

        def json(self):
            return {"steps": [{"type": "thought"},
                              {"type": "model_output", "content": [{"type": "text", "text": "hello"}]}]}
    calls = []
    monkeypatch.setattr(review.requests, "post", lambda url, **kw: calls.append((url, kw)) or R())
    assert review.ask_gemini("p", "secret-key", "m") == "hello"
    url, kw = calls[0]
    assert "secret-key" not in url and kw["headers"]["x-goog-api-key"] == "secret-key"


def test_stats_use_first_review_made_before_the_close():
    def log(exit_by, reviewed_at, verdict):
        return json.dumps({"symbol": "X", "exit_by": exit_by, "reviewed_at": reviewed_at,
                           "verdict": verdict, "news_rating": 50})
    review.LOG.write_text("\n".join([log(1, 10, "AVOID"), log(1, 20, "SUPPORTS"), log(2, 99, "SUPPORTS")]))
    closed = [{"symbol": "X", "exit_by": 1, "exit_time": 50, "r": -1.0},
              {"symbol": "X", "exit_by": 2, "exit_time": 60, "r": 2.0}]  # reviewed after it closed
    paper.path().write_text(json.dumps({"equity": 1, "open": None, "closed": closed, "last_bar": 0}))
    assert review.stats() == [{"verdict": "AVOID", "trades": 1, "win_rate": 0.0, "avg_r": -1.0,
                               "enough_data": False}]


def test_feed_filters_old_future_and_unsafe_items():
    now = time.time()

    def item(title, age_h, link="https://a"):
        return (f"<item><title>{title}</title><link>{link}</link>"
                f"<pubDate>{formatdate(now - age_h * 3600)}</pubDate></item>")
    xml = ("<rss><channel>" + item("good &lt;b&gt;x&lt;/b&gt;", 1) + item("old", 100) + item("future", -5)
           + item("bad link", 1, "javascript:x") + "<item><title>undated</title></item></channel></rss>").encode()
    assert [x["title"] for x in news.parse_feed("S", xml, now)] == ["good x"]
    with pytest.raises(ValueError):
        news.parse_feed("S", b"<!DOCTYPE x>" + xml, now)


def test_usage_limit_is_not_retried_and_timeouts_are_clear(monkeypatch):
    class Limited:
        status_code, text = 429, "limit"
    calls = []
    monkeypatch.setattr(review.time, "sleep", lambda s: None)
    monkeypatch.setattr(review.requests, "post", lambda *a, **k: calls.append(1) or Limited())
    with pytest.raises(review.ReviewError, match="429"):
        review.ask_gemini("p", "k", "m")
    assert len(calls) == 1

    def slow(*a, **k):
        assert k["timeout"][1] <= review.MAX_GEMINI_SECONDS
        raise review.requests.ReadTimeout
    monkeypatch.setattr(review.requests, "post", slow)
    with pytest.raises(review.ReviewError, match="no reply in time"):
        review.ask_gemini("p", "k", "m")
