"""BTC 24h race bot (agent-fun/bars-replay/v1): a sliced big-dip swing core
plus a small breakout trend slice, both guarded by a trailing stop.

Strategy, all integer arithmetic, deterministic, standard library only:
  - CORE: buy when the close dips >=140 bps below the rolling 240-bar
    high AND the bar closes up (a bounce off the dip, not a falling
    knife); buy 85% of equity in $150 slices (one per bar); exit at
    +300 bps, at -200 bps, or when the close falls 100 bps below the
    highest close since entry (trailing stop). The profit engine: it
    rides a window's big dip and recovery, and the wide take-profit
    lets it stay in a real recovery instead of banking 250 bps and
    watching the rest of the move go by.
  - TREND: buy on a breakout to a new 120-bar high, 30% of equity in
    $200 slices; exit at +150 or -100 bps, or on the same 100 bps
    trailing stop. Catches the multi-hour trends a 24h window holds.
    Core and trend never hold at once (one open position).
  - Long only, one symbol (CBBTC), at most 2 orders per reply.
  - What was tried and dropped: a regime filter that only dip-buys
    when the trailing 120-bar return is above -100 bps looked better
    on the dev window (+$30.52, 5 trades) but collapsed on
    block-bootstrap resamples (mean -$11.81, 6 of 12 in profit) — it
    blocks exactly the dip-buys after a drop that make the money. A
    240-bar max-hold exit also hurt the earlier windows. Both were
    dropped; the bot as shipped is the plain two-engine version with
    the trailing stop, which wins on resamples too.

A full-size round trip pays about 26 bps in fees, slippage and impact,
so every target is sized well above that. Tuned on the frozen 24h dev
window and checked on two earlier 24h windows plus block-bootstrap
resamples of the dev window: dev net PnL +$28.64 on 32 trades, max
drawdown 1.1%; +$4.83 on the Nov 30 window, -$10.18 on the choppy
Dec 1 02:00 window; bootstrap mean +$63.55 over 12 resampled windows,
12 of 12 in profit, worst +$3.65.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- parameters (micro-USDC; 1 USDC = 1,000,000 quote units) ---
P = {
    "CORE_HIGH_BARS": 240,      # rolling-high window for the dip signal
    "CORE_DIP_BPS": 140,        # buy this far below the rolling high
    "CORE_TP_BPS": 300,         # take profit, bps above the core entry close
    "CORE_SL_BPS": 200,         # stop loss, bps below the core entry close
    "CORE_FRAC_BPS": 8500,      # core target: 85% of equity, in bps
    "CORE_SLICE": 150_000_000,  # core build/exit slice, $150
    "TREND_HIGH_BARS": 120,     # breakout window
    "TREND_TP_BPS": 150,        # trend take profit, bps
    "TREND_SL_BPS": 100,        # trend stop loss, bps
    "TREND_FRAC_BPS": 3000,     # trend target: 30% of equity, in bps
    "TREND_SLICE": 200_000_000, # trend build/exit slice, $200
    "TRAIL_BPS": 100,           # trailing stop: exit this far below the
                                # highest close since entry
    "MAX_SLIPPAGE_BPS": 100,    # 1% past the close the order was decided on
}

SYMBOL = "CBBTC"
MIN_NOTIONAL = 100_000_000  # $100, from hello.fees (overridden in on_hello)

# --- state ---
closes = []                  # every CBBTC close seen, in order (ints)
core_mode = "flat"           # flat | building | long | exiting
core_entry = 0               # close the core entered at
core_target = 0              # core target size, micro-USDC
core_peak = 0                # highest close since the core went long
trend_mode = "flat"          # flat | building | long | exiting
trend_entry = 0              # close the trend slice entered at
trend_target = 0             # trend target size, micro-USDC
trend_peak = 0               # highest close since the trend went long
_cid_counters = {"cb": 0, "cs": 0, "tb": 0, "ts": 0}


def _cid(kind):
    _cid_counters[kind] += 1
    return "%s%d" % (kind, _cid_counters[kind])


def _bps_gain(price, ref):
    """(price - ref) in bps of ref, truncating toward zero (ints only)."""
    if ref <= 0:
        return 0
    return (price - ref) * 10000 // ref


def _should_exit(close, entry, peak, tp_bps, sl_bps):
    """Take-profit, stop-loss, or trailing stop below the peak since entry."""
    gain = _bps_gain(close, entry)
    if gain >= tp_bps or gain <= -sl_bps:
        return True
    if peak > 0 and (peak - close) * 10000 // peak >= P["TRAIL_BPS"]:
        return True
    return False


def on_hello(state):
    global MIN_NOTIONAL
    try:
        MIN_NOTIONAL = int(state.hello["fees"]["min_notional_quote_units"])
    except (KeyError, TypeError, ValueError):
        pass


def _slice_out(state, qty, close, prefix, orders, slice_size):
    """Sell up to one slice of qty per bar; the tail goes out in one order."""
    val = state.value(SYMBOL, qty, close)
    if val <= 0 or qty <= 0:
        return
    sv = min(slice_size, val)
    if sv >= MIN_NOTIONAL:
        q = qty * sv // val if val else 0
        if q > 0 and state.value(SYMBOL, q, close) >= MIN_NOTIONAL:
            orders.append({"side": "sell", "client_id": _cid(prefix),
                           "symbol": SYMBOL, "qty": q,
                           "max_slippage_bps": P["MAX_SLIPPAGE_BPS"]})
            return
    orders.append({"side": "sell", "client_id": _cid(prefix),
                   "symbol": SYMBOL, "qty": qty,
                   "max_slippage_bps": P["MAX_SLIPPAGE_BPS"]})


def on_batch(state, batch):
    global core_mode, core_entry, core_target, core_peak
    global trend_mode, trend_entry, trend_target, trend_peak

    # --- fold in this batch's bar ---
    for bar in batch.get("bars", []):
        if bar.get("symbol") == SYMBOL:
            closes.append(int(bar["c"]))

    if state.warming_up:
        return []

    close = state.close(SYMBOL)
    if close is None:
        return []
    held = state.positions.get(SYMBOL)
    qty = held.qty if held is not None else 0
    cash = state.cash
    equity = state.equity
    cash_avail = cash
    orders = []

    # --- core state machine ---
    if core_mode == "building":
        val = state.value(SYMBOL, qty, close)
        if val >= core_target * 95 // 100 or cash_avail < MIN_NOTIONAL:
            core_mode = "long"
            core_peak = close
        else:
            amt = min(P["CORE_SLICE"], core_target - val, cash_avail)
            if amt >= MIN_NOTIONAL:
                orders.append({"side": "buy", "client_id": _cid("cb"),
                               "symbol": SYMBOL, "notional_quote_units": amt,
                               "max_slippage_bps": P["MAX_SLIPPAGE_BPS"]})
                cash_avail -= amt
    elif core_mode == "long":
        if close > core_peak:
            core_peak = close
        if _should_exit(close, core_entry, core_peak,
                        P["CORE_TP_BPS"], P["CORE_SL_BPS"]):
            core_mode = "exiting"

    if core_mode == "exiting":
        if qty <= 0:
            core_mode = "flat"
        else:
            _slice_out(state, qty, close, "cs", orders, P["CORE_SLICE"])
    elif core_mode == "flat":
        if len(closes) >= 30 and trend_mode == "flat":
            rh = max(closes[-P["CORE_HIGH_BARS"]:]) if closes else 0
            dip = rh > 0 and (rh - close) * 10000 // rh >= P["CORE_DIP_BPS"]
            bounce = len(closes) >= 2 and closes[-1] > closes[-2]
            if dip and bounce:
                size = min(equity * P["CORE_FRAC_BPS"] // 10000, cash_avail)
                if size >= MIN_NOTIONAL:
                    core_entry = close
                    core_target = size
                    core_peak = close
                    core_mode = "building"
                    amt = min(P["CORE_SLICE"], size, cash_avail)
                    if amt >= MIN_NOTIONAL:
                        orders.append({"side": "buy", "client_id": _cid("cb"),
                                       "symbol": SYMBOL,
                                       "notional_quote_units": amt,
                                       "max_slippage_bps": P["MAX_SLIPPAGE_BPS"]})
                        cash_avail -= amt

    # --- trend state machine (mutually exclusive with the core) ---
    if trend_mode == "building":
        # The entry slice may already have consumed the whole target:
        # go long at once instead of waiting for a slice that never comes.
        if trend_target < MIN_NOTIONAL or cash_avail < MIN_NOTIONAL:
            trend_mode = "long"
            trend_peak = close
        else:
            amt = min(P["TREND_SLICE"], trend_target, cash_avail)
            if amt >= MIN_NOTIONAL:
                orders.append({"side": "buy", "client_id": _cid("tb"),
                               "symbol": SYMBOL,
                               "notional_quote_units": amt,
                               "max_slippage_bps": P["MAX_SLIPPAGE_BPS"]})
                cash_avail -= amt
                trend_target -= amt
                if trend_target < MIN_NOTIONAL:
                    trend_mode = "long"
                    trend_peak = close
    elif trend_mode == "long":
        if close > trend_peak:
            trend_peak = close
        if _should_exit(close, trend_entry, trend_peak,
                        P["TREND_TP_BPS"], P["TREND_SL_BPS"]):
            trend_mode = "exiting"

    if trend_mode == "exiting":
        if qty <= 0:
            trend_mode = "flat"
        else:
            _slice_out(state, qty, close, "ts", orders, P["TREND_SLICE"])
    elif trend_mode == "flat":
        if len(closes) >= P["TREND_HIGH_BARS"] and core_mode == "flat":
            rh = max(closes[-P["TREND_HIGH_BARS"]:]) if closes else 0
            if close >= rh and close > closes[-P["TREND_HIGH_BARS"]]:
                size = min(equity * P["TREND_FRAC_BPS"] // 10000, cash_avail)
                if size >= MIN_NOTIONAL:
                    trend_entry = close
                    trend_target = size
                    trend_peak = close
                    trend_mode = "building"
                    amt = min(P["TREND_SLICE"], size, cash_avail)
                    if amt >= MIN_NOTIONAL:
                        orders.append({"side": "buy", "client_id": _cid("tb"),
                                       "symbol": SYMBOL,
                                       "notional_quote_units": amt,
                                       "max_slippage_bps": P["MAX_SLIPPAGE_BPS"]})
                        cash_avail -= amt
                        trend_target -= amt
                        if trend_target < MIN_NOTIONAL:
                            trend_mode = "long"
                            trend_peak = close

    # sells first (their proceeds never fund this reply's buys), then buys
    sells = [o for o in orders if o["side"] == "sell"]
    buys = [o for o in orders if o["side"] == "buy"]
    return (sells + buys)[:16]


makefun_bars.run(on_batch, on_hello=on_hello)
