"""Gemini's own 3 ideas, separate from Python's results. UNTESTED: never used for trades.

python -m analyzer.gemini_scan

Gemini asks for public Binance data using the read-only tools below. They run on this PC,
don't use a Binance key and can't place orders. Gemini never sees Python's picks.
Python gets the entry price, checks the numbers and works out the size, profit and loss.
"""
import json
import time

from . import config as C
from . import scan
from .binance import BlockedError, Client, DataError
from .data import write_json
from .review import DEFAULT_MODEL, ReviewError, check_numbers, post_gemini, setting

PICKS = 3
MAX_COINS = 40          # coins Gemini can choose from
MAX_ROUNDS = 12         # requests to Gemini per scan (not counting retries)
MAX_DATA_CALLS = 30     # tool requests that fetch more Binance data per scan
MAX_SECONDS = 240
CANDLES = 50
INTERVALS = ("1h", "4h", "1d")
NEEDED = {"4h", "1d"}   # Gemini must look at both for every coin it picks
MIN_COMPARED = 8        # it must compare at least this many coins before picking
MIN_STOP_PCT = 0.003
MIN_RANGE_24H = 0.01    # leaves out stablecoins, which barely move

PROMPT = f"""You are doing an independent review of Binance USDT perpetual futures for a PAPER-TRADING
research tool. No real orders will be placed. Use only data returned by the tools, not your memory.

1. Call get_market to see the coins you can choose from.
2. Compare at least {MIN_COMPARED} different coins, not just the biggest ones. You MUST get both 4h and 1d candles
   for each of them using get_candles. You can only pick coins you checked this way. You can also use 1h candles and get_futures_info. You have at most {MAX_DATA_CALLS} data requests
   and {MAX_ROUNDS} turns, so request data for several coins in the same turn.
3. Call submit_picks with exactly {PICKS} different coins, best idea first. For each one, give LONG or SHORT,
   a stop price, a target price, an opinion score and a short reason.

Rules: the entry is the current market price. For LONG, stop < price < target. For SHORT,
target < price < stop. The stop must be {MIN_STOP_PCT:.1%} to {C.MAX_STOP_PCT:.0%} from the price. The target must be at least
as far from the price as the stop is. Trades last up to 7 days. Choose stops and targets using the
candles. In each reason, use at most 2 short sentences in simple English, mention what the data
shows, and include the main risk. Opinion scores compare your ideas. They are NOT chances of
winning, so don't promise profit. Use low scores if the ideas are weak.
If submit_picks returns errors, fix them and call it again."""


def _tool(name, description, properties=None, required=()):
    return {"type": "function", "name": name, "description": description,
            "parameters": {"type": "object", "properties": properties or {}, "required": list(required)}}


SYMBOL = {"type": "string", "description": "A symbol from get_market, such as BTCUSDT"}
TOOLS = [
    _tool("get_market", "Live list of the coins you can choose from, sorted by 24h trading volume."),
    _tool("get_candles", f"The last {CANDLES} CLOSED candles, oldest first.",
          {"symbol": SYMBOL, "interval": {"type": "string", "enum": list(INTERVALS)}}, ["symbol", "interval"]),
    _tool("get_futures_info", "Recent funding rates and current open interest for one coin.",
          {"symbol": SYMBOL}, ["symbol"]),
    _tool("submit_picks", f"Submit your final {PICKS} ideas, best first.", {"picks": {
        "type": "array", "items": {"type": "object", "properties": {
            "symbol": SYMBOL,
            "side": {"type": "string", "enum": ["LONG", "SHORT"]},
            "stop": {"type": "number"},
            "target": {"type": "number"},
            "opinion_score": {"type": "integer", "description": "0 to 100. Not a chance of winning."},
            "reason": {"type": "string"},
        }, "required": ["symbol", "side", "stop", "target", "opinion_score", "reason"]}}}, ["picks"]),
]


class ToolError(ValueError):
    """A mistake Gemini can fix. The message is sent back to it."""


def result_file():
    return C.RESULTS / "gemini_scan.json"


def log_file():
    return C.RESULTS / "gemini_picks_history.jsonl"


def closed_candles(client, symbol, interval):
    """The newest closed candles. Raises DataError if any are missing."""
    step = {"1h": 1, "4h": 4, "1d": 24}[interval] * 3_600_000
    last_open = client.server_time() // step * step - step  # the newest candle that has closed
    first_open = last_open - (CANDLES - 1) * step
    rows = client.klines(symbol, interval, first_open, last_open, limit=CANDLES)
    if [int(r[0]) for r in rows] != [first_open + i * step for i in range(CANDLES)]:
        raise DataError(f"{symbol}: some {interval} candles are missing")
    return {"symbol": symbol, "interval": interval,
            "columns": ["open_time_utc", "open", "high", "low", "close", "volume_million_usdt"],
            "candles": [[time.strftime("%Y-%m-%d %H:%M", time.gmtime(int(r[0]) / 1000)),
                         *(float(x) for x in r[1:5]), round(float(r[7]) / 1e6, 3)] for r in rows]}


class Tools:
    """The only things Gemini can do: read public data for allowed coins, and submit ideas."""

    def __init__(self, client, equity=C.START_EQUITY):
        self.client, self.equity = client, equity
        self.info, self.market = {}, None
        self.seen = {}      # symbol -> intervals Gemini has received
        self.data_calls = 0
        self.picks = None

    def load_market(self):
        now = self.client.server_time()
        self.info = {s: i for s, i in self.client.symbols().items() if i["status"] == "TRADING"
                     and now - i["onboardDate"] >= C.MIN_HISTORY_DAYS * C.DAY_MS}
        books = {b["symbol"]: b for b in self.client.get("/fapi/v1/ticker/bookTicker")}
        funding = {p["symbol"]: p for p in self.client.get("/fapi/v1/premiumIndex")}
        rows = []
        for t in self.client.get("/fapi/v1/ticker/24hr"):
            s = t["symbol"]
            if s not in self.info or s not in books or s not in funding:
                continue
            bid, ask, last = float(books[s]["bidPrice"]), float(books[s]["askPrice"]), float(t["lastPrice"])
            if bid <= 0 or ask < bid or last <= 0:
                continue
            spread = (ask - bid) / ((ask + bid) / 2) * 1e4
            volume = float(t["quoteVolume"])
            if (volume < C.MIN_MEDIAN_VOLUME or spread > C.LIVE_MAX_SPREAD_BPS
                    or (float(t["highPrice"]) - float(t["lowPrice"])) / last < MIN_RANGE_24H):
                continue
            rows.append({"symbol": s, "price": last, "change_24h_pct": float(t["priceChangePercent"]),
                         "volume_24h_million_usdt": round(volume / 1e6, 1), "spread_bps": round(spread, 2),
                         "latest_funding_pct": round(float(funding[s]["lastFundingRate"]) * 100, 4)})
        rows.sort(key=lambda r: -r["volume_24h_million_usdt"])
        if len(rows) < PICKS:
            raise DataError("not enough coins passed the basic checks")
        self.market = {r["symbol"]: r for r in rows[:MAX_COINS]}

    def allowed(self, symbol):
        if not isinstance(symbol, str) or symbol not in self.market:
            raise ToolError(f"{str(symbol)[:30]} isn't in get_market. Use a symbol from that list.")
        return symbol

    def count_data_call(self):
        if self.data_calls >= MAX_DATA_CALLS:
            raise ToolError("The data limit has been reached. Call submit_picks with coins you've already checked.")
        self.data_calls += 1

    def get_market(self, args):
        return list(self.market.values())

    def get_candles(self, args):
        symbol, interval = self.allowed(args.get("symbol")), args.get("interval")
        if interval not in INTERVALS:
            raise ToolError(f"interval must be one of {', '.join(INTERVALS)}")
        self.count_data_call()
        out = closed_candles(self.client, symbol, interval)
        self.seen.setdefault(symbol, set()).add(interval)
        return out

    def get_futures_info(self, args):
        symbol = self.allowed(args.get("symbol"))
        self.count_data_call()
        rates = self.client.funding(symbol, self.client.server_time() - 3 * C.DAY_MS)
        oi = self.client.get("/fapi/v1/openInterest", symbol=symbol)
        return {"symbol": symbol,
                "funding_last_3_days_pct": [round(float(r["fundingRate"]) * 100, 4) for r in rates],
                "open_interest_million_usdt": round(
                    float(oi["openInterest"]) * self.market[symbol]["price"] / 1e6, 2)}

    def check_pick(self, p):
        symbol = self.allowed(p.get("symbol"))
        missing = NEEDED - self.seen.get(symbol, set())
        if missing:
            raise ToolError(f"{symbol}: get its {' and '.join(sorted(missing))} candles first")
        if p.get("side") not in ("LONG", "SHORT"):
            raise ToolError(f"{symbol}: side must be LONG or SHORT")
        score, stop, target = p.get("opinion_score"), p.get("stop"), p.get("target")
        if type(score) is not int or not 0 <= score <= 100:
            raise ToolError(f"{symbol}: opinion_score must be a whole number from 0 to 100")
        if any(type(x) not in (int, float) or not 0 < x < 1e12 for x in (stop, target)):
            raise ToolError(f"{symbol}: stop and target must be prices above 0")
        if not isinstance(p.get("reason"), str) or not p["reason"].strip():
            raise ToolError(f"{symbol}: add a reason")

        book = self.client.get("/fapi/v1/ticker/bookTicker", symbol=symbol)
        bid, ask = float(book["bidPrice"]), float(book["askPrice"])
        if bid <= 0 or ask < bid or (ask - bid) / ((ask + bid) / 2) * 1e4 > C.LIVE_MAX_SPREAD_BPS:
            raise ToolError(f"{symbol}: the bid/ask spread is too wide now. Choose another coin.")
        side = 1 if p["side"] == "LONG" else -1
        entry = ask if side > 0 else bid
        stop_dist, target_dist = side * (entry - stop), side * (target - entry)
        if stop_dist <= 0 or target_dist <= 0:
            raise ToolError(f"{symbol}: stop or target is on the wrong side of the current price, {entry}")
        if not MIN_STOP_PCT <= stop_dist / entry <= C.MAX_STOP_PCT:
            raise ToolError(f"{symbol}: the stop is {stop_dist / entry:.2%} from the current price, {entry}. "
                            f"It must be {MIN_STOP_PCT:.1%} to {C.MAX_STOP_PCT:.0%}.")
        if target_dist < stop_dist:
            raise ToolError(f"{symbol}: the target must be at least as far from {entry} as the stop is")
        levels, why = scan.trade_levels(self.info[symbol], entry, side, stop_dist, target_dist, self.equity)
        if levels is None:
            raise ToolError(f"{symbol}: {why}. Choose other prices or another coin.")
        pick = {"symbol": symbol, "side": p["side"], **levels, "opinion_score": score,
                "reason": " ".join(p["reason"].split())[:400], "intervals": sorted(self.seen[symbol])}
        problems = check_numbers(pick, self.equity)
        if problems:
            raise ToolError(f"{symbol}: {'; '.join(problems)}")
        return pick

    def submit_picks(self, args):
        picks = args.get("picks")
        if not isinstance(picks, list) or len(picks) != PICKS or not all(isinstance(p, dict) for p in picks):
            raise ToolError(f"submit exactly {PICKS} picks")
        if len({str(p.get("symbol")) for p in picks}) != PICKS:
            raise ToolError("the coins must all be different")
        compared = sum(NEEDED <= seen for seen in self.seen.values())
        needed = min(MIN_COMPARED, len(self.market))
        if compared < needed:
            raise ToolError(f"you've compared {compared} coins. Get both 4h and 1d candles for at least {needed} "
                            "different coins, then choose the best 3")
        good, errors = [], []
        for p in picks:
            try:
                good.append(self.check_pick(p))
            except ToolError as e:
                errors.append(str(e))
        if errors:
            raise ToolError(" | ".join(errors))
        self.picks = good
        return {"accepted": True}

    def run(self, name, args):
        """Run one tool. Gemini's mistakes and small data problems are sent back to it."""
        actions = {"get_market": self.get_market, "get_candles": self.get_candles,
                   "get_futures_info": self.get_futures_info, "submit_picks": self.submit_picks}
        try:
            if name not in actions:
                raise ToolError("there is no tool with that name")
            if isinstance(args, str):
                args = json.loads(args)
            if not isinstance(args, dict):
                raise ToolError("the arguments must be an object")
            return actions[name](args)
        except BlockedError:
            raise  # stop: never try to get around a block
        except ToolError as e:
            return {"error": str(e)}
        except (DataError, ValueError, KeyError, IndexError, TypeError):
            return {"error": "That data isn't available. Choose another coin."}


def ask_for_picks(tools, key, model, progress=lambda n: None):
    """Let Gemini use the tools until its picks pass every check."""
    deadline = time.monotonic() + MAX_SECONDS
    steps = [{"type": "user_input", "content": [{"type": "text", "text": PROMPT}]}]
    last_error = ""
    for n in range(1, MAX_ROUNDS + 1):
        left = deadline - time.monotonic()
        if left < 5:
            break
        progress(n)
        # store=False tells Google not to save this as a stored chat, so we send every step each time.
        reply = post_gemini({"model": model, "input": steps, "tools": TOOLS, "store": False,
                             "generation_config": {"tool_choice": "any"}}, key, min(left, 90))
        new = reply.get("steps") if isinstance(reply, dict) else None
        if not isinstance(new, list) or not all(isinstance(s, dict) for s in new):
            raise ReviewError("Gemini's reply wasn't in the expected format")
        new = [s for s in new if s.get("type") != "user_input"]
        calls = [s for s in new if s.get("type") == "function_call"]
        if not calls:
            raise ReviewError("Gemini stopped before submitting its ideas")
        steps += new  # exactly as received, including its thought signatures
        for call in calls:
            out = tools.run(call.get("name"), call.get("arguments") or {})
            if tools.picks:
                return tools.picks
            if call.get("name") == "submit_picks" and "error" in out:
                last_error = out["error"]
            steps.append({"type": "function_result", "name": call.get("name"), "call_id": call.get("id"),
                          "result": [{"type": "text", "text": json.dumps(out, separators=(",", ":"))}]})
    raise ReviewError("Gemini didn't submit 3 valid ideas in time"
                      + (f". Last problem: {last_error[:300]}" if last_error else ""))


def run_and_save(for_scan, equity=C.START_EQUITY, client=None, progress=lambda n: None):
    """Never raises an error, so a Gemini problem can't affect Python's results.

    for_scan is the Python scan's time. It's only used to show both lists together.
    """
    result = {"for_scan": for_scan, "scanned_at": None, "model": None, "picks": [], "error": None,
              "coins_checked": [], "data_calls": 0}
    tools = None
    try:
        key = setting("GEMINI_API_KEY")
        if not key:
            raise ReviewError("Gemini isn't set up yet (see GUIDE.md)")
        result["model"] = setting("GEMINI_MODEL") or DEFAULT_MODEL
        tools = Tools(client or Client(retries=2), equity)
        tools.load_market()
        result["picks"] = ask_for_picks(tools, key, result["model"], progress)
    except ReviewError as e:
        result["error"] = str(e)
    except DataError as e:
        result["error"] = f"Binance data problem: {str(e)[:200]}"
    except Exception as e:
        result["error"] = f"Gemini's scan failed ({type(e).__name__})"
    if tools:
        result["coins_checked"], result["data_calls"] = sorted(tools.seen), tools.data_calls
    result["scanned_at"] = int(time.time() * 1000)
    try:
        write_json(result_file(), result)
        if result["picks"]:
            with open(log_file(), "a", encoding="utf-8") as fh:
                fh.write(json.dumps({k: result[k] for k in ("scanned_at", "model", "picks")}) + "\n")
    except OSError as e:
        print(f"Couldn't save Gemini's ideas ({type(e).__name__})", flush=True)
    return result


def show(result):
    print("\nGEMINI'S OWN IDEAS (untested, not trade signals)")
    if result["error"]:
        print("  " + result["error"].encode("ascii", "replace").decode())
    for n, p in enumerate(result["picks"], 1):
        print(f"{n}. {p['symbol']} {p['side']}  opinion {p['opinion_score']}/100 (not a win chance)\n"
              f"   entry {p['entry']}  stop {p['stop']}  target {p['target']}  "
              f"planned loss {p['planned_loss']} USDT\n   {p['reason'].encode('ascii', 'replace').decode()}")
    print(f"  Model: {result['model']} | coins checked: {', '.join(result['coins_checked']) or 'none'} | "
          f"data requests: {result['data_calls']}")


def main():
    saved = json.loads(scan.LATEST.read_text(encoding="utf-8")) if scan.LATEST.exists() else {}
    show(run_and_save(saved.get("scanned_at")))


if __name__ == "__main__":
    main()
