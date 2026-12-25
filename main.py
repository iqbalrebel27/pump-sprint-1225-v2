#!/usr/bin/env python3
"""Pump Sprint v3: tight, selective pump.fun paper strategy.

Protocol agent-fun/replay/v2 over stdin/stdout JSON lines.
hello/done: no reply. batch: exactly one reply. Deterministic, stdlib only.

Design: tiny 0.02 SOL probes, strict flow gates, max 3 open positions,
max 1.2 SOL total exposure, early partial banking, fast cuts, hammering
only confirmed winners, tiered drawdown brake. v3 changes ONLY the
urgency guardrail (v2 finished 1 mint short of the >=20 round-trip rule
despite a near-flat net): it now chases a 24-mint buffer from ~40% of
the window whenever the mint pace trails that target, with staged
ticket frequency/gates at 65%/80%, so compliance no longer depends on
a single late mint. Main strategy parameters are unchanged from v2.
"""
import sys
import json
from collections import defaultdict

SOL = 1_000_000_000
WINDOW_SLOTS = 54_000          # ~6h at ~2.5 slots/sec
FLOW_WINDOW = 900              # slots for flow statistics
PRICE_WINDOW = 1_800           # slots for price history

PROBE = int(0.020 * SOL)
TICKET = int(0.012 * SOL)
HAMMER_SIZES = [int(0.030 * SOL), int(0.040 * SOL)]
MAX_POSITIONS = 3
MAX_PER_MINT = int(0.25 * SOL)
MAX_EXPOSURE = int(1.20 * SOL)
MAX_BUY = int(0.03 * SOL)
MAX_HAMMER = int(0.05 * SOL)
BUY_SLIP = 1200
SELL_SLIP = 1800
MINT_TARGET = 24               # buffer above the >=20 round-trip guardrail


def u64(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


class Mint:
    __slots__ = ("mint", "first_slot", "last_trade_slot", "price", "peak",
                 "trough_after_peak", "real_reserve", "creator", "trades",
                 "prices", "entries", "banned", "exited_banked",
                 "last_buy_try", "last_sell_try")

    def __init__(self, mint, slot):
        self.mint = mint
        self.first_slot = slot
        self.last_trade_slot = slot
        self.price = 0.0
        self.peak = 0.0
        self.trough_after_peak = 0.0
        self.real_reserve = 0
        self.creator = None
        self.trades = []       # (slot, sol_lamports, is_buy, user, is_creator)
        self.prices = []       # (slot, price)
        self.entries = 0
        self.banned = False
        self.exited_banked = False
        self.last_buy_try = -10**9
        self.last_sell_try = -10**9

    def set_price(self, slot, price, real_reserve):
        if price > 0:
            self.price = price
            if price >= self.peak:
                self.peak = price
                self.trough_after_peak = price
            elif self.trough_after_peak == 0 or price < self.trough_after_peak:
                self.trough_after_peak = price
            self.prices.append((slot, price))
            cut = slot - PRICE_WINDOW
            while self.prices and self.prices[0][0] < cut:
                self.prices.pop(0)
        if real_reserve > 0:
            self.real_reserve = real_reserve

    def flow(self, slot, window=FLOW_WINDOW):
        """(net, buy_vol, sell_vol, unique_buyers, max_buyer_share,
        creator_share, n_trades, net_first_half, net_second_half) lamports."""
        cut = slot - window
        mid = slot - window // 2
        net = buy = sell = creator_vol = 0
        net1 = net2 = 0
        buyers = defaultdict(int)
        n = 0
        for (s, amt, is_buy, user, is_creator) in self.trades:
            if s < cut:
                continue
            n += 1
            signed = amt if is_buy else -amt
            net += signed
            if s < mid:
                net1 += signed
            else:
                net2 += signed
            if is_buy:
                buy += amt
                if user:
                    buyers[user] += amt
            else:
                sell += amt
            if is_creator:
                creator_vol += amt
        total = buy + sell
        max_share = (max(buyers.values()) / buy) if buyers and buy else 1.0
        creator_share = (creator_vol / total) if total else 0.0
        return (net, buy, sell, len(buyers), max_share, creator_share,
                n, net1, net2)

    def recent_net(self, slot, window=300):
        cut = slot - window
        return sum(a if b else -a for (s, a, b, _u, _c) in self.trades
                   if s >= cut)


class Agent:
    def __init__(self):
        self.caps_positions = 5
        self.caps_orders = 16
        self.caps_bps = 10_000
        self.mints = {}
        self.pos = {}          # mint -> dict(entry_price, peak, banks set,
        #                        adds, last_buy_slot, first_buy_slot,
        #                        banked_realized, ticket, door60)
        self.pending = {}      # client_id -> (mint, side, slot, quote)
        self.counter = 0
        self.first_slot = None
        self.peak_equity = 0
        self.bought_big = set()      # mints with filled buy >= 0.01 SOL
        self.roundtrips = set()      # mints with filled sell after that
        self.ticket_mints = set()    # mints ever bought as urgency ticket
        self.last_ticket_slot = -10**9
        self.dd_exit_done = False

    # ---------- helpers ----------
    def mint(self, name, slot):
        m = self.mints.get(name)
        if m is None:
            m = Mint(name, slot)
            self.mints[name] = m
        return m

    def cid(self):
        self.counter += 1
        return "o%d" % self.counter

    def progress(self, slot):
        if self.first_slot is None:
            return 0.0
        return max(0.0, min(1.0, (slot - self.first_slot) / WINDOW_SLOTS))

    # ---------- input handling ----------
    def on_hello(self, msg):
        caps = msg.get("caps") or {}
        if isinstance(caps.get("max_open_positions"), int):
            self.caps_positions = max(1, caps["max_open_positions"])
        if isinstance(caps.get("max_orders_per_batch"), int):
            self.caps_orders = max(1, min(16, caps["max_orders_per_batch"]))
        if isinstance(caps.get("max_order_bps_of_real_reserve"), int):
            self.caps_bps = caps["max_order_bps_of_real_reserve"]
        capital = u64((msg.get("capital") or {}).get("lamports"))
        if capital > 0:
            self.peak_equity = capital

    def ingest(self, msg, slot):
        for ev in msg.get("events") or []:
            if not isinstance(ev, dict):
                continue
            name = ev.get("mint")
            if not name:
                continue
            eslot = ev.get("slot") if isinstance(ev.get("slot"), int) else slot
            m = self.mint(name, eslot)
            kind = ev.get("event")
            vq = u64(ev.get("virtual_sol_reserves") or
                     ev.get("virtual_quote_reserves"))
            vt = u64(ev.get("virtual_token_reserves"))
            real = u64(ev.get("real_sol_reserves") or
                       ev.get("real_quote_reserves"))
            if kind == "CreateEvent":
                m.creator = ev.get("creator") or ev.get("user")
                m.first_slot = min(m.first_slot, eslot)
            if vt > 0 and vq > 0:
                m.set_price(eslot, vq / vt, real)
            elif real > 0:
                m.real_reserve = real
            if kind == "TradeEvent":
                amt = u64(ev.get("sol_amount"))
                user = ev.get("user")
                if ev.get("creator"):
                    m.creator = ev.get("creator")
                is_creator = bool(user and m.creator and user == m.creator)
                m.trades.append((eslot, amt, bool(ev.get("is_buy")),
                                 user, is_creator))
                m.last_trade_slot = max(m.last_trade_slot, eslot)
                cut = eslot - PRICE_WINDOW
                while m.trades and m.trades[0][0] < cut:
                    m.trades.pop(0)
        for mk in msg.get("marks") or []:
            if not isinstance(mk, dict) or not mk.get("mint"):
                continue
            mslot = mk.get("slot") if isinstance(mk.get("slot"), int) else slot
            m = self.mint(mk["mint"], mslot)
            vq = u64(mk.get("virtual_quote_reserves"))
            vt = u64(mk.get("virtual_token_reserves"))
            real = u64(mk.get("real_quote_reserves"))
            if vt > 0 and vq > 0:
                m.set_price(mslot, vq / vt, real)
            elif real > 0:
                m.real_reserve = real
        for f in msg.get("fills") or []:
            if not isinstance(f, dict):
                continue
            pend = self.pending.pop(f.get("client_id"), None)
            if f.get("status") != "filled" or not f.get("mint"):
                continue
            quote = u64(f.get("quote_lamports"))
            # fall back to the submitted size if the fill omits its quote
            if quote == 0 and pend is not None:
                quote = pend[3]
            if f.get("side") == "buy" and quote >= SOL // 100:
                self.bought_big.add(f["mint"])
            elif f.get("side") == "sell":
                if f["mint"] in self.bought_big:
                    self.roundtrips.add(f["mint"])
                st = self.pos.get(f["mint"])
                if st is not None:
                    st["banked_realized"] = True

    # ---------- main decision ----------
    def decide(self, msg):
        slot = msg.get("slot") if isinstance(msg.get("slot"), int) else 0
        if self.first_slot is None:
            self.first_slot = slot
        self.ingest(msg, slot)
        account = msg.get("account") or {}
        cash = u64(account.get("cash_lamports"))
        positions = {}
        for p in account.get("positions") or []:
            if isinstance(p, dict) and p.get("mint"):
                tok = u64(p.get("token_amount"))
                if tok > 0:
                    positions[p["mint"]] = (tok, u64(p.get("cost_lamports")))
        # sync internal position state with account truth; keep state for
        # buys still pending so a late fill does not lose its ticket flag
        # (a ticket mistaken for a normal position can sit open, blocking
        # the position cap and delaying its round-trip past the window)
        pending_buy_mints = {pm for (pm, ps, _sl, _q)
                             in self.pending.values() if ps == "buy"}
        for name in list(self.pos):
            if name not in positions and name not in pending_buy_mints:
                del self.pos[name]
        for name, (tok, cost) in positions.items():
            if name not in self.pos:
                m = self.mint(name, slot)
                entry = (cost / tok) if tok and cost else m.price
                self.pos[name] = {
                    "entry_price": entry, "peak": max(entry, m.price),
                    "banks": set(), "adds": 0, "last_buy_slot": slot,
                    "first_buy_slot": slot, "banked_realized": False,
                    "ticket": name in self.ticket_mints, "door60": False}
                if m.entries == 0:
                    m.entries = 1
            else:
                m = self.mints.get(name)
                if m and m.price > self.pos[name]["peak"]:
                    self.pos[name]["peak"] = m.price
        # equity / drawdown
        equity = cash
        for name, (tok, cost) in positions.items():
            m = self.mints.get(name)
            equity += int(tok * m.price) if (m and m.price > 0) else cost
        if equity > self.peak_equity:
            self.peak_equity = equity
        dd = 0.0
        if self.peak_equity > 0:
            dd = max(0.0, 1.0 - equity / self.peak_equity)
        prog = self.progress(slot)
        # drop stale pending orders whose fill never arrived
        self.pending = {k: v for k, v in self.pending.items()
                        if slot - v[2] <= 200}
        exposure = sum(cost for (_t, cost) in positions.values())
        pending_buy = sum(q for (_m, s, _sl, q) in self.pending.values()
                          if s == "buy")
        orders = []
        max_orders = self.caps_orders

        def sell(name, frac, reason):
            if len(orders) >= max_orders or name not in positions:
                return False
            tok, _cost = positions[name]
            amt = tok if frac >= 1.0 else max(1, int(tok * frac))
            amt = min(amt, tok)
            if amt <= 0:
                return False
            m = self.mints.get(name)
            if (m and frac < 1.0 and slot - m.last_sell_try < 40
                    and prog < 0.97):
                return False
            cid = self.cid()
            orders.append({"side": "sell", "client_id": cid, "mint": name,
                           "token_amount": str(amt),
                           "max_slippage_bps": SELL_SLIP})
            self.pending[cid] = (name, "sell", slot, 0)
            if m:
                m.last_sell_try = slot
                if reason == "stop":
                    m.banned = True
                if frac >= 1.0 and reason in ("bank", "door", "trail"):
                    m.exited_banked = True
            return True

        # ----- urgency guardrail accounting (v3) -----
        # Projected round-trips: completed ones, plus mints already bought
        # >=0.01 SOL and still open / awaiting their sell fill, plus buys
        # still pending. Chase a 24-mint buffer, not exactly 20.
        pending_sell_mints = {pm for (pm, ps, _sl, _q)
                              in self.pending.values() if ps == "sell"}
        projected_mints = (
            self.roundtrips
            | (self.bought_big & set(positions))
            | (self.bought_big & pending_sell_mints)
            | {pm for (pm, ps, _sl, q) in self.pending.values()
               if ps == "buy" and q >= SOL // 100})
        projected = len(projected_mints)
        # pace needed to reach the buffer by ~90% of the window
        pace_expected = MINT_TARGET * min(1.0, prog / 0.90)
        urgency_need = (projected < MINT_TARGET and 0.40 <= prog < 0.92
                        and (projected < pace_expected or prog >= 0.65))
        ticket_interval = (120 if prog >= 0.80
                           else 200 if prog >= 0.65 else 250)
        urgency = (urgency_need and dd < 0.35
                   and slot - self.last_ticket_slot >= ticket_interval)
        urgency_limit = min(self.caps_positions,
                            MAX_POSITIONS + (1 if prog >= 0.65 else 0))
        ticket_open = sorted(
            (self.pos[n]["first_buy_slot"], n) for n in positions
            if self.pos[n]["ticket"])
        oldest_ticket = ticket_open[0][1] if ticket_open else None

        # ----- exits first -----
        flatten = prog >= 0.97
        dd_exit = dd >= 0.20 and not self.dd_exit_done
        for name in sorted(positions):
            tok, cost = positions[name]
            st = self.pos[name]
            m = self.mints.get(name)
            price = m.price if m else 0.0
            entry = st["entry_price"]
            pnl = (price / entry - 1.0) if (price > 0 and entry > 0) else 0.0
            if flatten or dd_exit:
                sell(name, 1.0, "bank" if pnl > 0 else "stop")
                continue
            if m and m.real_reserve >= 78 * SOL:
                sell(name, 1.0, "door")
                continue
            # tickets always close: after >=100 slots, at +/-8%, once no
            # new buys are allowed (>=92%), or early (age >=40) when the
            # urgency chase needs the position slot for the next mint
            if st["ticket"] and (slot - st["first_buy_slot"] >= 100
                                 or pnl >= 0.08 or pnl <= -0.08
                                 or prog >= 0.92
                                 or (urgency_need and name == oldest_ticket
                                     and len(positions) >= urgency_limit
                                     and slot - st["first_buy_slot"] >= 40)):
                sell(name, 1.0, "bank" if pnl > 0 else "stop")
                continue
            if pnl <= -0.10:
                sell(name, 1.0, "stop")
                continue
            peak_pnl = (st["peak"] / entry - 1.0) if entry > 0 else 0.0
            if peak_pnl >= 0.15 and price > 0 and price <= st["peak"] * 0.88:
                sell(name, 1.0, "trail")
                continue
            if m:
                net, buy, sellv, _u, _c, _cr, n, _n1, _n2 = m.flow(slot)
                total = buy + sellv
                if (n >= 6 and net <= -int(0.8 * SOL) and total > 0
                        and buy / total < 0.35):
                    sell(name, 1.0, "stop" if pnl < 0 else "bank")
                    continue
                if (slot - m.last_trade_slot > 600 and pnl < 0.05
                        and slot - st["first_buy_slot"] > 600):
                    sell(name, 1.0, "bank" if pnl > 0 else "stop")
                    continue
                if m.real_reserve >= 60 * SOL and not st["door60"]:
                    if sell(name, 0.50, "door"):
                        st["door60"] = True
                    continue
            for thr, frac in ((0.20, 0.30), (0.45, 0.30), (0.90, 0.25)):
                if pnl >= thr and thr not in st["banks"]:
                    if sell(name, frac, "bank"):
                        st["banks"].add(thr)
                    break
        if dd_exit:
            self.dd_exit_done = True

        # ----- buys -----
        sold_this_batch = {o["mint"] for o in orders if o["side"] == "sell"}
        # urgency / urgency_need / urgency_limit computed above, before
        # exits, so old tickets can be closed to free a slot in this batch
        entries_blocked = (prog >= 0.92 or (dd >= 0.12 and not urgency))

        def try_buy(m, size, kind):
            nonlocal cash, exposure, pending_buy
            if len(orders) >= max_orders or m.mint in sold_this_batch:
                return False
            if any(pm == m.mint and ps == "buy" and slot - psl < 60
                   for (pm, ps, psl, _q) in self.pending.values()):
                return False
            cap_real = int(m.real_reserve * 0.005) if m.real_reserve else size
            cap_bps = int(m.real_reserve * self.caps_bps / 10_000) \
                if m.real_reserve else size
            size = min(size, cap_real, cap_bps)
            if size < SOL // 100:      # keep every buy >= 0.01 SOL
                return False
            cur_cost = positions.get(m.mint, (0, 0))[1]
            if cur_cost + size > MAX_PER_MINT:
                return False
            if exposure + pending_buy + size > MAX_EXPOSURE:
                return False
            if size > cash:
                return False
            cid = self.cid()
            orders.append({"side": "buy", "client_id": cid, "mint": m.mint,
                           "quote_lamports": str(size),
                           "max_slippage_bps": BUY_SLIP})
            self.pending[cid] = (m.mint, "buy", slot, size)
            cash -= size
            exposure += size
            m.last_buy_try = slot
            if kind == "ticket":
                self.ticket_mints.add(m.mint)
            if m.mint not in positions:
                m.entries += 1
                self.pos[m.mint] = {
                    "entry_price": m.price, "peak": m.price, "banks": set(),
                    "adds": 0, "last_buy_slot": slot,
                    "first_buy_slot": slot, "banked_realized": False,
                    "ticket": kind == "ticket", "door60": False}
            else:
                st = self.pos[m.mint]
                st["last_buy_slot"] = slot
                if kind == "ticket":
                    st["ticket"] = True
                if kind == "hammer":
                    st["adds"] += 1
            return True

        if not entries_blocked:
            # hammer confirmed winners first
            for name in sorted(positions):
                st = self.pos[name]
                m = self.mints.get(name)
                if not m or st["adds"] >= 2 or st["ticket"]:
                    continue
                if slot - st["last_buy_slot"] < 80:
                    continue
                entry = st["entry_price"]
                pnl = (m.price / entry - 1.0) if entry > 0 and m.price else 0
                if pnl < 0.40 and not st["banked_realized"]:
                    continue
                net, buy, sellv, uniq, conc, _cr, n, _a, _b = m.flow(slot)
                if net < int(0.8 * SOL) or uniq < 8 or conc > 0.35:
                    continue
                size = min(HAMMER_SIZES[st["adds"]], MAX_HAMMER)
                try_buy(m, size, "hammer")

            # fresh selective entries
            open_count = len(positions)
            limit = min(MAX_POSITIONS, self.caps_positions)
            if open_count < limit and dd < 0.12:
                cands = []
                for m in self.mints.values():
                    if m.mint in positions or m.banned or m.price <= 0:
                        continue
                    if m.entries >= 2 or (m.entries >= 1
                                          and not m.exited_banked):
                        continue
                    if slot - m.first_slot < 30:
                        continue
                    if slot - m.last_buy_try < 200:
                        continue
                    if m.real_reserve < 5 * SOL:
                        continue
                    net, buy, sellv, uniq, conc, creator, n, n1, n2 = \
                        m.flow(slot)
                    total = buy + sellv
                    if (uniq < 8 or n < 10 or net < int(0.8 * SOL)
                            or total == 0 or buy / total < 0.65
                            or conc > 0.35 or creator > 0.20):
                        continue
                    dip = (m.peak > 0 and m.trough_after_peak > 0
                           and m.trough_after_peak <= 0.78 * m.peak
                           and m.price >= 1.04 * m.trough_after_peak
                           and m.price <= 0.92 * m.peak
                           and m.recent_net(slot) > 0)
                    win = [p for (_s, p) in m.prices]
                    momentum = False
                    if win:
                        lo, hi = min(win), max(win)
                        momentum = (lo > 0 and m.price >= 1.15 * lo
                                    and n1 > 0 and n2 > 0
                                    and m.price >= 0.95 * hi)
                    if not (dip or momentum):
                        continue
                    # prefer never-entered mints: diversifies round-trips
                    score = net / SOL + uniq * 0.05 - conc \
                        + (2.0 if m.entries == 0 else 0.0)
                    cands.append((-score, m.mint, m))
                cands.sort(key=lambda x: (x[0], x[1]))
                probe = PROBE // 2 if dd >= 0.06 else PROBE
                for _s, _n, m in cands:
                    if len(positions) + sum(
                            1 for o in orders if o["side"] == "buy"
                            and o["mint"] not in positions) >= limit:
                        break
                    try_buy(m, min(probe, MAX_BUY), "probe")

            # urgency guardrail ticket (staged gate, most liquid first).
            # Only mints not already counted toward the buffer: re-buying
            # a counted mint wastes the ticket without adding a round-trip.
            if urgency:
                # a position sold in this same batch frees its slot, so
                # closing the oldest ticket above unblocks this buy
                open_now = len(positions) \
                    - len(sold_this_batch & set(positions)) + sum(
                    1 for o in orders if o["side"] == "buy"
                    and o["mint"] not in positions)
                if open_now < urgency_limit:
                    if prog >= 0.80:
                        min_uniq, min_net, min_n = 3, -int(0.8 * SOL), 3
                    elif prog >= 0.65:
                        min_uniq, min_net, min_n = 4, -int(0.3 * SOL), 4
                    else:
                        min_uniq, min_net, min_n = 5, 0, 5
                    cands = []
                    for m in self.mints.values():
                        if m.mint in positions or m.banned or m.price <= 0:
                            continue
                        if m.mint in projected_mints \
                                or m.mint in self.bought_big:
                            continue
                        if slot - m.first_slot < 30:
                            continue
                        if slot - m.last_buy_try < 250:
                            continue
                        if m.real_reserve < 3 * SOL:
                            continue
                        net, buy, sellv, uniq, conc, _cr, n, _a, _b = \
                            m.flow(slot)
                        if uniq < min_uniq or net < min_net or n < min_n:
                            continue
                        cands.append((-(m.real_reserve + net), m.mint, m))
                    cands.sort(key=lambda x: (x[0], x[1]))
                    for _s, _n, m in cands:
                        if try_buy(m, TICKET, "ticket"):
                            self.last_ticket_slot = slot
                            break
        return orders


def main():
    agent = Agent()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        if kind == "hello":
            agent.on_hello(msg)
        elif kind == "batch":
            try:
                orders = agent.decide(msg)
            except Exception:
                orders = []
            out.write(json.dumps({"type": "reply",
                                  "seq": msg.get("seq"),
                                  "orders": orders}) + "\n")
            out.flush()
        elif kind == "done":
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
