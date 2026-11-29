"""Dashboard: press the button to scan, then see the results. It can't place orders."""
import json
import time

import pandas as pd
import streamlit as st

from analyzer import config as C
from analyzer import paper, review
from analyzer.backtest import VERDICT
from analyzer.job import ScanJob
from analyzer.lock import is_busy
from analyzer.scan import LATEST, load_verdict

st.set_page_config(page_title="Futures Scanner", layout="wide")


@st.cache_resource
def get_job():
    return ScanJob()


def read(path):
    for _ in range(5):  # the file may be in the middle of being replaced
        try:
            return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        except (PermissionError, FileNotFoundError):
            time.sleep(0.1)
    return None


def when(ms):
    """Show the time in this PC's time zone."""
    return time.strftime("%Y-%m-%d %I:%M %p", time.localtime(ms / 1000))


job = get_job()
approved, _, reason = load_verdict()

st.title("Binance Futures Scanner")
st.caption("Paper trading only. This app can't place orders. Futures trading can lose money quickly, "
           "and past results don't guarantee future profit.")
if not approved:
    st.error(f"**The strategy isn't approved, so every scan will say NO TRADE.** {reason}. "
             "Any coins shown are unproven and for research only.")

running = job.running()
busy = not running and is_busy()
left, right = st.columns([3, 1])
if left.button("Find the best coins now", type="primary", disabled=running or busy, width="stretch"):
    job.start()
    st.rerun()
if right.button("Refresh", width="stretch"):
    st.rerun()

now_ms = time.time() * 1000
bar_ms = now_ms // C.BAR_MS * C.BAR_MS
if busy:
    st.info("Another scan or data update is running. Press Refresh when it has finished.")
elif now_ms - bar_ms > C.LIVE_MAX_SIGNAL_AGE_MIN * 60_000:
    st.caption(f"You can scan now, but signals from the last 4h candle are too old to use. "
               f"The next candle closes at {when(bar_ms + C.BAR_MS)}. Scan soon after that.")


@st.fragment(run_every=2)
def show_progress():
    if not job.running():
        st.rerun()  # finished: reload the page with the new results
    done, message = job.progress()
    st.progress(done, text=message)


if running:
    show_progress()
else:
    failure = job.failure()
    if failure:
        st.error("The last scan didn't finish, so there's no new result. Don't use any older signal.")
        with st.expander("Show details"):
            st.code(failure, language=None)

tab_scan, tab_test, tab_paper = st.tabs(["Results", "Backtest", "Paper trades"])

with tab_scan:
    s = read(LATEST)
    if running:
        st.info("The results will appear here when the scan finishes.")
    elif failure:
        st.info("Older results are hidden because the last scan didn't finish.")
    elif s is None:
        st.info("No results yet. Press **Find the best coins now**.")
    else:
        fresh = False
        if s["status"] == "DATA ERROR":
            st.error(f"DATA ERROR: {s['message']}")
        else:
            # Check the age again now, because the saved scan gets older.
            age = (time.time() * 1000 - s["bar_close"]) / 60_000
            fresh = s["fresh"] and 0 <= age <= C.LIVE_MAX_SIGNAL_AGE_MIN
            if s["status"] in ("LONG", "SHORT") and approved and fresh:
                st.success(f"{s['status']}: {s['message']}")
            elif s["status"] in ("LONG", "SHORT"):
                st.warning("NO TRADE: this signal has expired or is no longer approved.")
            else:
                st.warning(f"NO TRADE: {s['message']}")
        checked = f" | Coins checked: {s['coins_checked']}" if "coins_checked" in s else ""
        st.caption(f"Scanned: {when(s['scanned_at'])}{checked} | Strategy: {s.get('params', 'none')}")

        rev = read(review.REVIEW)
        if rev and rev.get("scanned_at") != s["scanned_at"]:
            rev = None  # this review is for an older scan
        if s["shortlist"] and rev is None:
            st.info("This scan hasn't been reviewed yet.")
        elif s["shortlist"] and rev["gemini_error"]:
            st.info(f"Gemini review: {rev['gemini_error']}")

        for n, x in enumerate(s["shortlist"], 1):
            usable = s["status"] in ("LONG", "SHORT") and approved and fresh
            label = ("BEST" if n == 1 else f"#{n}") if usable else f"#{n} - RESEARCH ONLY, NOT A TRADE"
            with st.container(border=True):
                st.subheader(f"{label}: {x['symbol']} {x['side']}")
                cols = st.columns(5)
                cols[0].metric("Entry", f"{x['entry']:g}")
                cols[1].metric("Stop-loss", f"{x['stop']:g}")
                cols[2].metric("Take-profit", f"{x['target']:g}")
                cols[3].metric("Position value", f"{x['notional']:,.0f} USDT")
                cols[4].metric("Planned loss", f"{x['planned_loss']:,.2f} USDT")
                oi = f"{x['open_interest_usdt'] / 1e6:,.1f}M USDT" if x["open_interest_usdt"] else "not available"
                past = f"{x['past_avg_r']} R" if x["past_avg_r"] is not None else "none"
                st.caption(f"Ranking score {x['score']}/100 (not a chance of winning) | Past trades {x['past_trades']}, "
                           f"average {past} | Spread {x['spread_bps']} bps | Latest funding "
                           f"{x['funding_rate']:.4%} | Open interest {oi} (info only) | "
                           f"Exit by {when(x['exit_by'])}")
                problems = rev["number_problems"].get(x["symbol"]) if rev else None
                if problems:
                    st.error("Number check found a problem: " + "; ".join(problems))
                elif problems == []:
                    st.caption("Python's number check: OK")
                g = rev["reviews"].get(x["symbol"]) if rev else None
                if g:
                    rating = "none" if g["news_rating"] is None else f"{g['news_rating']}/100"
                    st.write(f"**Gemini news check: {g['verdict']}** | news rating {rating} "
                             "(an opinion, not a chance of winning)")
                    # Plain text only: the headlines and Gemini's reply are untrusted.
                    st.text(g["reason"])
                    for i in g["headline_ids"]:
                        h = rev["headlines"][str(i)]
                        st.text(f"- {h['source']}, {when(h['time'])}: {h['title']}\n  {h['link']}")
        if s.get("removed") or s.get("errors"):
            with st.expander("Removed coins and data errors"):
                st.json({"removed": s.get("removed"), "errors": s.get("errors")})

with tab_test:
    v = read(VERDICT)
    if approved:
        st.success("The strategy passed every check. This approves it for PAPER trading only.")
    else:
        st.error(f"Strategy not approved: {reason}")
    if v and "walk_forward" in v:
        m = v["walk_forward"]
        cols = st.columns(5)
        cols[0].metric("Past win rate", f"{m['win_rate']:.1%}")
        cols[1].metric("Return after costs", f"{m['return']:+.2%}")
        cols[2].metric("Profit factor", f"{m['profit_factor']:.2f}")
        cols[3].metric("Biggest drop", f"{m['max_drawdown']:.1%}")
        cols[4].metric("Trades", m["trades"])
        st.caption("These are past results, not the chance that the next trade wins. A profit factor below 1 "
                   "means the losses were bigger than the profits.")
        for name, ok in v["checks"].items():
            st.write(("✅ " if ok else "❌ ") + name)
        rows = {"Walk-forward": m, "Same trades, double costs": v.get("stress"),
                "Holdout": v.get("holdout"), "Long trades": v.get("by_side", {}).get("long"),
                "Short trades": v.get("by_side", {}).get("short")}
        rows.update({f"Strategy: {k}": r for k, r in v.get("by_strategy", {}).items()})
        st.dataframe(pd.DataFrame({k: r for k, r in rows.items() if r}).T)
        st.caption("avg_r is the average result per trade, where -1 is about the planned loss. Drawdown is "
                   "measured when trades close, so drops during a trade aren't included. Don't choose only the "
                   "best-looking rows: they may just have been lucky.")
        btc = v["btc_buy_and_hold"]
        st.write(f"**Holding BTC over the same period (no leverage):** return {btc['return']:+.0%}, "
                 f"biggest drop {btc['max_drawdown']:.0%}")
        st.dataframe(pd.DataFrame(v["folds"]))

with tab_paper:
    for research, title in ((False, "Approved strategy"), (True, "Research only (unproven)")):
        st.subheader(title)
        p = read(paper.path(research))
        if p is None:
            st.info("Not started yet.")
            continue
        cols = st.columns(3)
        cols[0].metric("Paper balance (closed trades)", f"{p['equity']:,.2f} USDT",
                       f"{p['equity'] / C.START_EQUITY - 1:+.2%}")
        cols[1].metric("Closed trades (aim for 50+ over 8-12 weeks)", len(p["closed"]))
        closed = pd.DataFrame(p["closed"])
        cols[2].metric("Average R", f"{closed.r.mean():.3f}" if len(closed) else "none yet")
        if p["open"]:
            t = p["open"]
            st.write(f"**Open:** {t['side']} {t['symbol']} | entry {t['entry']:g} | stop {t['stop']:g} | "
                     f"target {t['target']:g} | checked up to {when(t['checked_to'])}")
        if len(closed):
            for col in ("entry_time", "exit_time"):
                closed[col] = closed[col].map(when)
            st.dataframe(closed[["symbol", "side", "entry_time", "entry", "exit_time", "exit", "reason", "pnl", "r"]])
        ratings = review.stats(research)
        if ratings:
            st.write("**Gemini's verdicts compared with paper-trade results**")
            st.dataframe(pd.DataFrame(ratings))
            st.caption(f"Don't rely on a row with fewer than {review.MIN_STATS_TRADES} trades.")
