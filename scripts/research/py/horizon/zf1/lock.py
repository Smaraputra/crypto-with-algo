# ruff: noqa: E501
"""**HORIZON ZF1 LOCK (study id `horizon-zf1`, 0 trials, a measurement).** This text is the specification. The code beside it is part of the lock: `lock_digest()` is the sha256 of the bytes of every `horizon/zf1/*.py` file, sorted by name: for each file in name order the hash is fed the file name in UTF-8, a NUL byte, the file's bytes and a NUL byte, as `horizon-f1` builds its own. The owner signs `lock_digest()` after the checks of rule 12, the dry run of rule 11 and an Opus gate. Nothing is changed after the first real run.

**Rule 1. The question.** Lighter's standard account pays no fee. On the judged weeks (2026-02-09 to 2026-06-28, venue documentation dated in section 5) its taker orders were held 300 ms, its resting orders were placed after 200 ms and its cancels were held 200 ms. A premium account paid a fee by staking tier, its taker orders were held 200 ms at no stake down to 140 ms at 500,000 staked LIT, and its cancels and post-only orders were not held. The venue changed these values after the span (today a standard account's resting orders are not delayed and its cancels are held 300 ms, and every premium tier is held 140 ms). This study uses the values in force on its dates. The Lighter track, the plan of record from 2026-11-11 to 2026-12-02 and parked as a venue idea since 2026-12-02 (owner: "Sandbox (Recommended)"), rests on the premise that an account of the zero-fee class is not systematically picked off by the faster class. Two measurements on real fills of the past test that premise. This study is a backtest measurement. It proposes no forward test, no forward lab and no live order. Check C8 found that only three markets are ever eligible on the judged weeks (ETH, BTC and SOL) and that BTC and ETH hold 0.977 of the pooled weight `W` in leg M and 0.965 in leg T, so the verdict of each leg over these 20 weeks is in effect a statement about BTC and ETH on Lighter, SOL holding the rest (0.023 and 0.035), and says nothing measured about any market that was never eligible.

- M, the maker leg: is the one-second markout of a fill worse when the resting order belonged to a zero-fee account than when it belonged to a premium account?
- T, the taker leg: does a zero-fee taker pay more price drift, from the print-mid proxy one documented hold before its execution to its first match, than a premium taker over its own hold?

What each answer leads to. Lighter is parked (owner, 2026-12-02). Every outcome below is a number on file for a later owner decision on whether to reopen Lighter, and nothing else. No outcome starts, schedules or cancels the fill probe, lab-v5, the 100 USD pilot, a forward lab or a forward test, and none is proposed here. No outcome changes a frozen lock, a paper book or any rule or reading of `horizon-f1`, whose verdict is read by its own lock whatever this study finds.

| Leg | PASS | FAIL | CANNOT BE DECIDED |
| :--- | :--- | :--- | :--- |
| T | On file: over the dense perp markets of the span, zero-fee taker events did not show more drift over their 300 ms hold than premium events over their own tier hold (140 to 200 ms): the interval of the extra drift lay wholly below the line. It does not show what the hold costs an order sent on fast information, because the two classes are different traders | On file: the estimated extra drift reached the line and its interval excluded zero, with both interval ends, in scaled bps and as a part of the reference spread. Any later proposal to trade on Lighter as a standard-account taker, an f1 pass included, quotes it | On file as not decided, in its named form. No rerun on this span |
| M | On file: the interval of the maker cost of zero-fee resting orders lay wholly below the line. Resting orders at a standard account stay unbuilt and untested | On file: the estimated maker cost of zero-fee resting orders reached the line and its interval excluded zero, with both interval ends. Any later proposal of resting orders at a standard account on Lighter quotes it | As for leg T |

WHAT A VERDICT IS ABOUT. Every perp market that passes the density rule carries the verdict, the stock, currency and commodity perps included (owner decisions 3 and 10). Within each kept week the estimate weights the two-class market-minutes by `n_Z x n_P / (n_Z + n_P)` with no market cap (owner decision 9), and then averages the kept weeks with equal weight (rule 7). Each market's difference is read against its own spread proxy, held between the floor and the cap of rule 4 item 5 (owner decision 8). A PASS therefore says: on the dense perp markets of Lighter, for fills labelled by their fee value, the zero-fee class is not picked off by the stated share of the bounded spread proxy or more, in the week-equal mean of fill-weighted week values. Inside a week the markets with the most two-class fills decide, and a busy week counts no more than a quiet kept week. Check C8, rerun on the 20 judged weeks, found three markets ever eligible (ETH, BTC and SOL) and BTC and ETH holding 0.977 of the pooled weight `W` in leg M and 0.965 in leg T, so the verdict is in effect theirs (rule 1). Its first run, on the 25 weeks of draft 22, found five markets and 0.968 and 0.830, and is superseded. The result also reports each market's mean share of the week weight across the kept weeks, which is its share of the verdict. It is no market's own verdict, and a material cost on a small market can sit inside a pooled PASS. The measurement describes the accounts that traded. It is not a forecast of what one new 10 USD account would pay.

**Rule 2. Data, span, markets and population.**

1. Source: the public trade archive of Lighter core mainnet, one Parquet file per UTC day, `https://aws-public-blockchain.s3.amazonaws.com/v1.1/lighter/core/mainnet/trades/date=YYYY-MM-DD/trades.parquet`. Every read goes through `horizon/zf1/data.py`, which enforces the guards below. The package imports no other research package and lives outside `scripts/research/py/lighter/`.
2. `SPAN_FIRST = 2026-02-09`: the first Monday on or after the first UTC day on which a trade row of a perp market, counted before the clock drop of rule 2 item 5, carries a fee value of class `P` (rule 3), moved later where C10 says so. C2 read that day as 2025-06-26 (taker) and 2025-06-27 (maker). C10 moves it: the premium taker hold changed when the staking tiers went live on 2026-02-08 after 12:30 UTC (section 3, row C10, owner 2026-12-20), so the span starts on the Monday after. `EXCLUDED_MONTHS = 2025-01, 2025-02, 2025-03, 2025-04, 2025-05, 2025-06, 2025-07, 2025-08, 2025-09, 2025-10, 2025-11, 2025-12` (C4: in each of these months `transaction_time` is zero on more than 1% of the trade rows of perp markets, on all of them from 2025-01 to 2025-11 and on 77.5% in 2025-12. C7 adds no month). No excluded month lies inside the span. The judged weeks are therefore at most the 20 ISO weeks from 2026-02-09 to 2026-06-28. A week with any day in an excluded month is not a judged week. An excluded month inside the span leaves `SPAN_FIRST` and `HARD_LAST` unchanged. `HARD_LAST = 2026-06-30`. A JUDGED WEEK is an ISO week (Monday 00:00 UTC to the next Monday) that lies wholly inside `SPAN_FIRST` to `HARD_LAST`. The last judged week ends on Sunday 2026-06-28. The file of the day before `SPAN_FIRST` and the files of 2026-06-29 and 2026-06-30 give reference prices and no judged unit, and every stop, drop count and list of this text applies to them as to any file. A unit belongs to the minute and the week of its event clock `x` (rule 7 item 1). It is judged when that week is a judged week and the file it was read from is neither one of those three files nor a file of a month in `EXCLUDED_MONTHS`, so no unit of a reference-only file or of an excluded month is ever judged, whatever its `x`. The month of a file, and of a row in checks C4 and C7, is the month of the file's date.
3. Nothing dated 2026-07-01 or later is opened, with no override. A row whose event clock is at or after 2026-07-01 00:00:00 UTC is dropped. No file of the quote tape is opened. The Robinhood Chain dataset is not read.
4. PERP MARKETS: the entries of `markets.json` (the static market list that `lighter/fold_trades.py` wrote from the venue's API, version 3, read as a file and pinned by its sha256 in the anchor) whose `market_type` is exactly `perp`, whatever the underlying (crypto, stock, currency, commodity or index). A delisted market that the file still lists is a perp market like any other. A market of any other type (spot, and any type the file names besides `perp`) and a market id that the file does not list are left out of everything and counted with their rows. `NON_CRYPTO` = the perps whose underlying is a stock, currency, commodity or index, listed by symbol from `markets.json` before any outcome. The list was fixed in step S10b from the perp market ids and symbols of `markets.json` (extracted with no other field, `perp_symbols.json` sha256 118440fa0ab2c7dc016047f0f40b1a80f7ebbcb60ccce1bdc1b03e1e25e62212), before the density record existed, and is the file `non_crypto.json` (sha256 f1a04507749c9bf6c7f838b4199720e1bf38dc19a0f741522f4db1559c32027a): 109 of the 243 perps, by market id: 48 `PAXG`, 92 `XAU`, 93 `XAG`, 96 `EURUSD`, 97 `GBPUSD`, 98 `USDJPY`, 99 `USDCHF`, 100 `USDCAD`, 105 `USDKRW`, 106 `AUDUSD`, 107 `NZDUSD`, 108 `HOOD`, 109 `COIN`, 110 `NVDA`, 111 `PLTR`, 112 `TSLA`, 113 `AAPL`, 114 `AMZN`, 115 `MSFT`, 116 `GOOGL`, 117 `META`, 121 `CRCL`, 122 `MSTR`, 123 `BMNR`, 128 `SPY`, 129 `QQQ`, 136 `XCU`, 137 `INTC`, 138 `AMD`, 139 `SNDK`, 140 `SAMSUNG`, 141 `HYUNDAI`, 142 `KRCOMP`, 143 `SKHYNIX`, 145 `WTI`, 146 `XPD`, 147 `XPT`, 148 `HANMI`, 150 `URA`, 151 `ASML`, 152 `DIA`, 153 `IWM`, 154 `BOTZ`, 155 `MAGS`, 156 `STRC`, 158 `NATGAS`, 159 `BRENTOIL`, 160 `HYUNDAIUSD`, 161 `SKHYNIXUSD`, 162 `SAMSUNGUSD`, 164 `MU`, 165 `ORCL`, 166 `EWY`, 167 `CRWV`, 168 `TSM`, 169 `SOXX`, 170 `WHEAT`, 173 `SPACEX`, 174 `MRVL`, 175 `CBRS`, 176 `GME`, 177 `BABA`, 178 `LITE`, 179 `TTWO`, 180 `US500`, 181 `US100`, 182 `H100`, 186 `RKLB`, 187 `DELL`, 188 `IBM`, 189 `NBIS`, 191 `NOW`, 192 `OPENAI`, 193 `ANTHROPIC`, 194 `SPCX`, 195 `DRAM`, 196 `BE`, 197 `SOXL`, 198 `USDHKD`, 199 `MINIMAX`, 200 `BYD`, 201 `TENCENT`, 202 `SMIC`, 203 `XIAOMI`, 204 `POPMART`, 205 `ZHIPU`, 206 `ARM`, 207 `AAOI`, 208 `NOK`, 209 `QCOM`, 210 `AVGO`, 211 `BB`, 216 `SKHY`, 217 `CXMT`, 218 `GEV`, 220 `UNITREE`, 222 `SOXS`, 223 `WDC`, 224 `AXTI`, 225 `KIOXIA`, 226 `KORU`, 227 `US10Y`, 228 `MRNA`, 229 `STABLECOINX`, 230 `SHEIN`, 4096 `OURA`, 4647 `TUR30`, 7829 `IREN`, 8286 `ASELS`. The calls that needed public listing descriptions to resolve an ambiguous symbol are listed in section 3 after the table. Every other perp is a crypto perp.
5. A PRINT is a row of a perp market with `trade_type` equal to `trade`. Rows of any other `trade_type` (liquidation, deleverage, market settlement), rows whose two account ids are equal or of which either account id is missing (null or 0), and rows whose event clock `x` (rule 3 item 1) is null or zero are dropped before anything else. Rows whose event clock is null or zero are counted per month and market, and by maker and taker class (such a row is placed before or after `SPAN_FIRST` by the date of its file), in the density record, and C4 keeps a month only while they are at most 1% of its trade rows of perp markets. Rows of other trade types, a null `trade_type` included, are counted per month by type. Rows whose ids cannot be shown to differ are not known to be trades between two accounts. Their count per month is reported and is part of the coverage of check C7. A dropped row is neither a unit nor a reference price.
6. THE DENSITY RULE, per perp market and judged week:
   - (a) COVERAGE: of the market's judged prints in the week (rule 2 item 2), the share for which the reference of rule 4 is defined at both `x - D_Z` and `x + H` is at least `COVER_MIN = 0.80`. This is counted from the clock and the side alone, never from a price, a size or an amount.
   - (b) A SPREAD: the market-week has a measured spread (rule 4 item 2).
   - A market-week that meets (a) and (b) is ELIGIBLE. The command `density` writes every eligible market-week with its counts, and per leg its usable cells and its weight `W` (rule 7), into a record whose sha256 is in the registration anchor. The run uses that list and no other, recomputes the counts, and stops if one differs.
   - C8 does not move `SPAN_FIRST`. It can strike a leg (rule 8 item 6).
   - There is no minimum number of two-class cells per market. Draft 2 had one (500) so that the cap could not lift a thin market. With fill weights a thin market weighs what it holds.
   - A market enters in the first week it is eligible and leaves when it is not. Nothing asks a market to exist at the end of the span, so a market that was delisted counts for the weeks it was dense, and a market listed late counts from then.
7. Population of leg M: every judged print of an eligible market-week (one maker fill each). Population of leg T: every judged taker event of an eligible market-week (rule 6). Usable cells and `W` count judged units only. A print that is not judged (from a reference-only file or a file of an excluded month) still serves as a reference price.
8. THE SEALED SPAN. Every file this study reads (the archive days from 2025-01-17 to 2026-06-30, the fold days of the same dates, `markets.json`) lies inside 2025-01-01 to 2026-10-31, the span the owner sealed for the research sandbox on 2026-12-02. This study is not a sandbox study. It reads those files under this lock, as a registered test with its own lock may. For the sandbox it follows that (a) the archive does not join the sandbox, whatever this study finds, (b) every figure of this study's checks, dry run on real patterns and result that is computed from prices of the span (spreads, markouts, drifts, `S_ref`, `SHARE`) is a figure computed on returns from 2025-01-01 onward in the sense of clause C11 of the sandbox confirmation rule, so no sandbox brief, scan, nomination or lock cites it or is written from it, (c) the result record is named, by its two verdicts only, in the exposure list of clause C4 of every sealed read whose coins include a coin that this study read on Lighter. What the result shows of the span: price changes of one second and less around fills on Lighter, by fee class, and a trade-based spread, pooled over markets and weeks, with views by month and by market. It holds no price level, no return over a minute or longer, no figure of Binance and no ranking of coins by return. It says nothing about drift at the bar sizes the sandbox studies (one hour and longer), and no figure of it can stand in for or calibrate the sandbox's cost model on Binance perps. The research lead, who also writes sandbox study briefs, may read this study's full result (owner, 2026-12-03), and the safeguards are item 8 (b) (no sandbox brief, scan, nomination or lock cites it or is written from it) and item 8 (c) (the exposure list).
9. ALREADY READ ON THIS ARCHIVE. The fold (eight columns, no account id, no fee) by `lighter-l1` for 2025-07-01 to 2026-06-30 and by `horizon-l1` for 2025-01-17 to 2026-06-30, a liquidation-only pass (no account id, no fee) by `horizon-l1` for the same dates, and the fold and that pass by `horizon-l1c` for 2026-07-01 to 2026-10-31. No earlier study read the account id or fee columns. The bound `HARD_LAST = 2026-06-30` keeps this study inside the span of the pull and away from the f1 read span. The slice 2026-07-01 to 2026-10-31 is not an unread holdout (`horizon-l1c` read it).

**Rule 3. Fields.**

1. EVENT CLOCK `x`: `transaction_time`, in integer microseconds (C4: present, and neither null nor zero, on every trade row of perp markets from 2026-01 to 2026-06). Prints of a market are ordered by `(x, id)`. The unit of `x` is `us` (microseconds, C4) and is asserted on every file. Every print kept after the drops of rule 2 items 3 and 5 has its clock within six hours of its block time, else the run stops (rule 9 item 3).
2. SIDE: `s = +1` when `is_maker_ask` is true (the taker bought), `s = -1` otherwise. The maker bought when `s = -1`.
3. ACCOUNTS AND ORDERS: the maker account is `ask_account_id` when `is_maker_ask` is true, else `bid_account_id`. The taker account is the other one. The taker order id is `bid_id` when `is_maker_ask` is true, else `ask_id`.
4. PRICE: the raw integer `price`. Only ratios of two prices of the same market are used. `bps(a, b) = 10,000 x ln(a / b)`.
5. FEE CLASS of one side of a print, from the value `f` of that side's fee column (`maker_fee` for the maker, `taker_fee` for the taker, both 32-bit integers, C1). The values are fee rates in millionths, not amounts (C2), so 196 is 0.0196%:
   - `Z` (zero-fee): `f` is null or 0. Null is read as zero only from `SPAN_FIRST` on, where C2 shows that positive values exist.
   - `P` (premium): `f` is in `{20, 28, 30, 32, 34, 36, 38, 39, 40}` for a maker or `{196, 200, 210, 224, 238, 252, 266, 273, 280}` for a taker. The flat values 20 and 200 are the Premium fee before the staking tiers went live on 2026-02-08 after 12:30 UTC, the others the eight staked-LIT tiers from then (C2 by month, section 5 by date). The venue now names this account type Advanced (formerly Premium). It is class `P` here and is not the class `ADV` below.
   - `PLUS`: `f` is in `{50}` in both roles (0.5 bps). `ADV` (a standard account's advanced order, 1 bp on TWAP, advanced orders and RFQ, a label of this text and not the venue's Advanced tier): `f` is in `{100}` in both roles. `OTHER`: any other value.
   - Stated choice for a value that could belong to two classes (S7): the Plus fee documented after the span (40 maker, 100 taker) would make 40 ambiguous among makers and 100 among takers. No taker value 100 is on a perp print of the span (C2). The maker value 40 cannot be told apart by its fee value alone: it is assigned to `P` from the documented tier schedule (the first Premium tier, which appears with the other tiers in 2026-02, while 50 appears in both roles only from 2026-05), and 50 is read as Plus. The effect of any misclassification is not measured. Check S8 counted account types under this choice. No value is in two sets. The sets are the file `sets.json` (sha256 1323c89b16e457bcab9f1d6469b75626c5620474d0ed1c70d64730b90d3cb923), and every positive fee value on a perp print of the span is in one of them.
   - Only `Z` and `P` enter a judged number. The other classes are counted and reported.

**Rule 4. The reference price and the spread.**

1. THE REFERENCE. The archive holds trades, not quotes, so the reference is a mid proxy built from prints. For a market and a clock `u`: `a(u)` is the price of the last print with `s = +1` and `x <= u`, `b(u)` the price of the last print with `s = -1` and `x <= u`. `M(u) = (a(u) + b(u)) / 2` when both exist with `x > u - STALE`, `STALE = 5,000,000` microseconds. Otherwise `M(u)` is undefined. "Last" is by `(x, id)`.
2. THE SPREAD OF A MARKET-WEEK (owner decision 8, owner decision 13, choice A). No quoted spread exists for the span. The spread is the trade-based proxy the program already uses, taken from the per-minute fold of this archive (`lighter/fold_trades.py`, version v1, read as files): for every minute of the week in which the fold row has both `last_buy_px` and `last_sell_px` and `|last_buy_ts - last_sell_ts| <= 2,000` ms, `y = 10,000 x (last_buy_px - last_sell_px) / ((last_buy_px + last_sell_px) / 2)`. With at least `SPREAD_MIN_MINUTES = 500` such minutes in the week, `S_kv` is the median of `y`. With fewer, the market-week has no measured spread and is not eligible. The fold holds no account id and no fee field, so nothing computed from it can be a difference between classes.
3. THE REFERENCE SPREAD: `S_ref = 0.5715069191350133` bps is the median of `S_kv` over the market-weeks of the perp markets with symbol exactly `BTC`, `ETH` or `SOL` in the judged weeks (the rerun of C11 on the judged weeks of this draft, 60 market-weeks, spread record sha256 72124d6d0240294323dde96daefc6b8c9b6a4829f7d58b92e0ce2d44dd2f9470). The first run of C11, on the 25 weeks of draft 22, read 0.5478915957342726 bps over 75 market-weeks (spread record sha256 0c292ecdea52e02d821eafccc8b15d63002db57551b05c47c1652f16e9f605d6) and is superseded.
4. THE SHARE: `SHARE = 0.10 / S_ref = 0.17497600930423018` (the rerun of C11. The first run read 0.18251785714285715). The owner's line of 0.10 bps a fill was set against the cheapest markets. `SHARE` is that line expressed as a part of their spread, in the same proxy that is then applied to every market, so no figure from a live order book is mixed with the proxy.
5. FLOOR AND CAP: `S*_kv = min(max(S_kv, 0.5 x S_ref), 10 x S_ref)`. A market's line is `SHARE x S*_kv` bps a fill, which is 0.10 bps where `S*_kv = S_ref`, never below 0.05 bps and never above 1.00 bps.
6. FROZEN BEFORE ANY OUTCOME: the command `spread` reads only the four fold columns named above and `market_id` and `minute`, for fold days up to 2026-06-30, and writes every `S_kv` with its count of minutes, `S*_kv`, `S_ref` and `SHARE` into a record whose sha256 is in the registration anchor. Each fold day file must match the `output_sha256` of its manifest line, and the fold manifest must have the sha256 that the registration anchors of `lighter-l1` and `horizon-l1` hold (`f95f46b0...2f9924`), so the source was pinned before this study existed. The run recomputes nothing of it and reads the record.

**Rule 5. Leg M, the maker markout.** For a print `j` with clock `x_j`, price `p_j` and side `s_j`: `m_j = -s_j x bps(M(x_j + H), p_j)`, `H = 1,000,000` microseconds, clipped to `[-CLIP, CLIP]`, `CLIP = 50` bps. `m_j` is the resting order's fill against the mid proxy one second later: the half spread it earned, less the move against it. A negative `m_j` means the move was larger than the half spread. The class of the unit is the maker's fee class. Print `j` itself may be `a` or `b` at `x_j + H`.

**Rule 6. Leg T, the delay drift** (owner decision 2: each class over its own delay). A TAKER EVENT is the set of prints of one market that share the taker account, the side and the clock `x` (C6: in every month of the judged weeks more than 1% of taker order ids carry more than one clock value, 0.113 to 0.150 in 2026-01 to 2026-06, so the event is market, taker account, side and `x`, and the taker order id does not define it). Its price `p_e`, its side `s_e`, its class and, for rule 2 item 2, its file are those of its print with the smallest `id` (the first match). Events whose prints differ in the taker's fee class are counted by month in the density record (return-free) and stay in (rule 9 item 2). For a hold `D`: `g_e(D) = s_e x bps(p_e, M(x_e - D))`, clipped to `[-CLIP, CLIP]`. A positive `g_e` means the taker filled at a worse price than the mid proxy `D` before its fill. The class of the unit is the taker's fee class. The judged value is `g_e(D_Z)` for class `Z` and `g_e(D_P(f_e))` for class `P`, where `f_e` is the taker fee value of the event's first-match print. `D_Z = 300,000` microseconds. `D_P` is the documented taker hold of the premium tier that the fee value names (section 5, copies dated 2026-02-10 to 2026-07-10): `D_P(280) = 200,000`, `D_P(273) = 195,000`, `D_P(266) = 190,000`, `D_P(252) = 180,000`, `D_P(238) = 170,000`, `D_P(224) = 160,000`, `D_P(210) = 150,000`, `D_P(196) = 140,000`, and `D_P(200) = 150,000` for the flat fee of before the tiers (copies dated 2026-01-30 and 2026-02-10), all in microseconds. Every value of the taker set of class `P` has a hold, and no other value has one. Events whose prints carry more than one taker fee value of class `P` are counted by month in the density record (return-free) and take the hold of the first match. The venue publishes no arrival time of an order, so the hold is assumed and not observed. `g` contains the half spread paid at the fill. That part cancels in the class difference only as far as both classes meet the same spread inside a cell.

**Rule 7. The estimator, the same for both legs.**

1. CELL: one market and one UTC minute (`floor(x / 60,000,000)`). A unit with an undefined reference is left out and counted. A cell is USABLE when it holds `n_Z >= 1` and `n_P >= 1` units with a defined reference. Its difference is `d = mean of the Z values - mean of the P values`, each unit weighted equally. Its weight is `w = n_Z x n_P / (n_Z + n_P)`.
2. SCALING BY THE MARKET'S OWN SPREAD: the scaled difference of a usable cell of market `k` in week `v` is `e = d x S_ref / S*_kv`. It is the cell's difference in basis points of a market as wide as the reference. `e >= 0.10` says the same as `d >= SHARE x S*_kv`.
3. WEEK VALUE, by fills with no cap: `U_v = sum(w x e) / sum(w)` over every usable cell of every eligible market in the week. A market's weight in the week is `W_kv = sum(w)` over its own cells. A week is KEPT when its usable cells number at least `MIN_CELLS_WEEK = 5,000`. There is no minimum number of markets: a week in which one market holds all the two-class fills is that market's week. `MIN_CELLS_WEEK` stays because every kept week counts the same in the estimate, so a week with few two-class fills would enter as noise at full weight.
4. ESTIMATE: `theta = mean of U_v` over the `n` kept weeks. `sd` is their standard deviation with `ddof 1`. `r` is the lag-one autocorrelation of the kept weeks in date order, `r = sum_{i=2..n}((U_i - theta)(U_{i-1} - theta)) / sum_{i=1..n}((U_i - theta)^2)`, and `r+ = min(max(r, 0), 0.8)`. `SE = sd / sqrt(n) x sqrt((1 + r+) / (1 - r+))`.
5. INTERVAL: `theta` plus or minus `t.ppf(1 - 0.05 / 4, n - 1) x SE`. That is a nominal two-sided 97.5% per leg, aiming at 95% for the two legs together under the week dependence approximation. Its coverage at 12 to 20 weeks is not verified: `r` is estimated from 11 to 19 adjacent pairs, kept weeks on either side of a gap are read as neighbours, dependence beyond one lag is not modelled, and at the cap `r+ = 0.8` the standard error is that of one ninth of the weeks (about 2.2 independent weeks of 20) while the t quantile keeps `n - 1` degrees of freedom. The interval is conditional on the selected cells and the frozen spreads.
6. WHY THE WEEK IS THE CLUSTER: fills of one day share volatility, spread and the mix of accounts across all markets at once, and that mix moves slowly. All markets of a week are folded into one number, so dependence between markets cannot narrow the interval, and `r+` widens it when weeks still move together. The spreads are fixed numbers from the frozen record, so the interval of `theta` is the interval of the pooled, spread-scaled difference and needs no further step. The null of each leg, as a formula: `E[U_v] = 0` for every kept week `v`, the week values exchangeable apart from first-order autocorrelation.
7. HARM SIGN: `h_M = -theta_M` and `h_T = theta_T`, with interval ends `h_lo` and `h_hi`. A positive `h` is a cost to the zero-fee class, in basis points of a reference-wide market. `h / S_ref` is the same cost as a part of the spread.

**Rule 8. Kill line and verdict, per leg.**

1. THE KILL LINE as approved: "the interval of the difference contains zero". It is reported for each leg as yes or no. It answers a separate question from the verdict: an interval of `[-0.02, 0.08]` contains zero and reads PASS.
2. THE SIZE LINE (owner decisions 1 and 8): a part `SHARE` of each market's own spread a fill. On the scaled values of rule 7 that is one number, `LINE = 0.10`, and `h >= LINE` is the same statement as "the week-equal mean of the fill-weighted week values of the difference over the market's bounded spread proxy `S*_kv` is at least `SHARE`".
3. PASS: the data clauses of rule 9 hold and `h_hi < LINE`. When the interval also lies above zero the leg reads "PASS, with a measured cost of `h` scaled bps a fill, `h / S_ref` of the spread".
4. FAIL: the data clauses hold, `h_lo > 0` and `h >= LINE`. A FAIL shows that the estimated cost reached the line and that the cost is above zero. It does not show that the cost is at or above the line, which would need `h_lo >= LINE`. The interval ends are reported with it.
5. CANNOT BE DECIDED: every other case, and every case in which a data clause fails. Its two forms are named in the result: "too wide" (`h_lo <= 0` and `h_hi >= LINE`) and "shown, size unresolved" (`h_lo > 0`, `h < LINE <= h_hi`).
6. REGISTERED LEGS: `M and T` (the rerun of C8: each leg keeps all 20 judged weeks, the floor being 12). C4 strikes no leg: the clock is present on every judged month. A leg that C4 or C8 strikes before the signature is not registered and not judged: no estimate, verdict or view of rule 10 is computed for it, and the result names it with the check that struck it and holds nothing else of it. The passes may form its counts and sums in memory beside those of the registered leg, the stops of rule 9 item 3 (the recount of the density rule included) apply to them, and nothing of them is written or printed. If both are struck the study is not registered.

**Rule 9. Data clauses, exclusions and stop rules.**

1. Data clauses, per leg: (x) at least `MIN_WEEKS = 12` kept weeks, (y) over the eligible market-weeks of kept weeks the share of units with an undefined reference is at most 20% in each class and the two classes' shares differ by at most 5 points, (z) the dry run of rule 11 gave the leg a recovery factor of at least 0.5 (`RECOVERY_M = 7.010901992931987`, `RECOVERY_T = 4.038514176111263`, and for BTC, ETH and SOL alone `RECOVERY_M_BES = 7.010901992931987` and `RECOVERY_T_BES = 4.038514176111263`, reported beside the pooled values, which they equal because every eligible market-week of the span is a BTC, ETH or SOL market-week, 43 of 43 in the rerun of C5, and the dry run's eligible set equals it on all 36 seeds. Under setting N, `LINE` then stands for a plant-equivalent size of 0.0143 in leg M and 0.0248 in leg T (`0.10 / factor`), the same for the pooled set and for BTC, ETH and SOL alone, which is not a true size).
2. Exclusions are those of rule 2 items 2 to 6, rule 3 item 5 and rule 7 items 1 and 3, and no others. No account, hour or size is excluded from a judged number, and no day except by rule 2 items 2 and 3 and rule 7 item 3. Clipped values are counted. Two consecutive prints of a market whose prices differ by more than a factor of 5 are counted and listed, and the units they touch stay in, clipped. (The `horizon-l1` panel found no such jump in any perp market on these dates at the minute level.)
3. The run stops before any statistic is computed when: a day file of the span is missing or its sha256 differs from the registration anchor, a column named in rule 3 is absent, a required field (`id`, `is_maker_ask`, the price, and the taker order id when rule 6 groups by it, which it does not, since C6 fired) is null on a print (a row with a null `market_id` is not a print and is counted by rule 2 item 4, a row with a null `trade_type` is not a print and is counted by rule 2 item 5), a file holds a row dated after `HARD_LAST` by its block time, a recomputed count of the density rule differs from the frozen record, the spread record's sha256 differs from the anchor, a print with a price at or below zero, `S_ref` at or below zero or not finite (the study is then not registered), a print kept after the drops of rule 2 items 3 and 5 whose clock is more than six hours from its block time, an `id` that appears on two such kept prints of one market within three consecutive day files, a pair `(market_id, id)` that appears twice among the rows of one day file whose price is read (the trade rows of perp markets, before the drops of rule 2 items 3 and 5), a check of the run's own consistency fails (a perp market id outside the 32-bit integer range, an account id missing from the account index built for the pass, a print with no row in its price source), or the working tree differs from the signed digest. A day file that is missing or whose sha256 differs from the anchor, a spread record whose sha256 differs from the anchor, and a working tree that differs from the signed digest are found by the refusals of rule 12, which hash the day files but read no row of them, so the command refuses instead of stopping. It also stops, before any statistic is written or printed, when a value of `U_v`, `theta`, `r` or `SE` of a registered leg is not finite. A reported figure of rule 10 that is not finite, or that has fewer than two weeks, is written as n/a with its reason and stops nothing.
4. One run. The pass over all days finishes before any statistic is written or printed, and no per-day or per-market outcome goes to a log. A run that stops with an error before it has written the first-real-run mark of rule 12 is not the run. It is logged, and a code defect or a change of a filled value of this text is corrected only by an amendment the owner signs. After the first real run any change needs a new study id.
5. No part is rerun with another horizon, hold, cell, cluster, density rule, weighting, spread, share or reference price.

**Rule 10. Reported, not judged** (descriptive, cannot rescue or sink a leg).

- Markets: the number of eligible markets by week, each market's share of the pooled weight over the span, each market's mean share of the week weight `W_kv / sum_k W_kv` over the kept weeks with zero in a kept week where it has no usable cell (its share of the verdict), and the share of BTC and ETH together by week. Both legs in plain basis points with no scaling. Both legs for BTC, ETH and SOL alone (in scaled bps and in bps), for all other eligible markets alone, for crypto perps and for all other perps, for each of the ten markets with the most weight (in bps, as a part of its spread, and against its own line), the line in bps of the twenty markets with the most weight, with equal weight per market, and the lowest and highest estimate when one market is left out. The number of markets at or above their own line. How many market-weeks sit at the floor and at the cap of rule 4, and the weight they hold.
- Classes and windows: the level of `m` and `g` by class (mean and median). The classes `PLUS`, `ADV` and `OTHER`. The `PLUS` against `Z` difference (same hold, different fee: a difference there points at who the accounts are, not at the hold). Leg T with both classes at 300 ms, both at 140 ms (the shortest premium hold), class `Z` alone against zero, and class `Z` at 600 ms. The spread-free drift `s_e x bps(M(x_e - 1), M(x_e - D))`, where `x_e - 1` is one microsecond before the event. The same over the window before the hold, `[x_e - 2D, x_e - D]`. Leg M at 100 ms, 5 s and 30 s. Leg M by maker class crossed with taker class.
- Cuts: both legs by month, by size band of the print (under 1,000, 1,000 to 10,000, 10,000 to 100,000, 100,000 USD and above), weighted by USD, without 2025-10-10 (outside the judged weeks, so this view equals the full leg), and without the largest account of each class. The share of each class's units held by its ten largest accounts. No account id appears in a result, a log or a report.

How the reported figures are computed. Every difference view of a leg is reported in the harm sign of rule 7 item 7, with the zero-fee class (or `PLUS` against `Z`, `PLUS` in its place) as the class whose harm is shown. A figure "in bps" is in plain bps. Every other difference view of a leg is in scaled bps unless it says otherwise, and a level view and a median are in plain bps. BTC, ETH and SOL alone are pooled over the three. The number of markets at or above their own line counts, among the eligible markets that hold a judged unit of class `Z` or `P` in the leg, those whose view has at least two weeks and whose scaled `h` is at or above `LINE`, and the n/a markets among them (fewer than two weeks, or a figure that is not finite) are given as a count beside it. An eligible market that holds no such unit is in neither count. The levels of `g` for `Z` and `P` are at their own holds. A taker event whose prints include a null `usdc_amount` has no USD sum. A market is at or above its own line when its scaled `h` (the point estimate) is at or above `LINE`, and its plain-bps `h` is shown beside its line in bps of (g). A difference view (any cut, subset or window above) uses the estimator of rule 7 on its own units, over the kept weeks of its leg, with clause (x) of rule 9 reported and not applied. A level view (one class, or class `Z` against zero) takes as the week value the mean of that class's clipped values in the week, and `theta` and its interval follow rule 7 items 4 and 5. A median is read from a histogram of the clipped values in bins of 0.01 bps on `[-CLIP, CLIP]`. With equal weight per market, every eligible market of a week weighs the same in `U_v`. The size band and the USD weight of a taker event are those of the summed USD amount of its prints. A kept week in which a view has no usable cell (no unit, for a level view) is left out of that view, and the view reports the number of weeks it used. With equal weight per market, a market counts in a week only when it has a usable cell in that week. A cut by month or by date takes its units by `x`. The remaining views are defined as follows. (a) Weighted by USD: in a cell each class's mean is weighted by the USD amounts of its units, and `w = u_Z x u_P / (u_Z + u_P)` with `u_Z` and `u_P` the classes' USD sums in the cell. The USD amount of a print is `usdc_amount / 10^6` (the column holds USDC in units of 10^-6, checked in C1). C1 found rows whose `usdc_amount` differs from size times price: 30,672 rows on 155 days to 2026-06-30, 23,779 of them on 2025-10-10 (0.38% of that day), and 1,885 rows on 70 days inside the judged weeks (fold manifest `rows_size_price_mismatch`). The run reads no size and cannot tell those rows apart, so view (a) and the size bands use `usdc_amount` as recorded, and the result says so beside them. A unit whose USD amount is null, not finite or not positive weighs 0, falls in no size band, and is counted. A cell enters the USD view only when `u_Z > 0` and `u_P > 0`, its USD sums, its weighted class means and `w` are finite, and `w` is above zero. (b) Leg M by maker class crossed with taker class: the `Z` against `P` maker difference within each taker class (`Z`, `P`), by the estimator of rule 7. (c) Class `Z` at 600 ms: a level view of `g_e(600 ms)` of class `Z`. The 600 ms is the fill delay of `horizon-f1` (section 2), not a hold of the venue, so check C10 does not change it. (d) The spread-free drift and the window before the hold: difference views, each class at its own hold as in the judged leg, each value clipped to `[-CLIP, CLIP]`. (e) The levels of `g` for `PLUS`, `ADV` and `OTHER`: at 300 ms. The copies of the fee page dated inside the span document no Plus account and no `ADV` hold, so 300 ms, the standard taker hold of the span, is an assumption for all three (C10). It need not equal `D_Z` by rule, and equals it here. (f) A market's figure "as a part of its spread": its scaled `h` and interval ends divided by `S_ref`. (g) "Most weight": per leg, by the market's share of the pooled `W` over the kept weeks. A market's line in bps is `SHARE` times the median of its `S*_kv` over its eligible market-weeks of kept weeks. (h) "The largest account of each class" and "its ten largest accounts": per leg and role, by the number of judged units in eligible market-weeks of kept weeks, ties broken by the smaller account id, held in memory only. A median is pooled over the units of the view's kept weeks and reported as the centre of its bin, a value of exactly `CLIP` falls in the top bin and of exactly `-CLIP` in the bottom bin.

What the result must say beside every number: (i) the reference is a proxy from prints. The dry run measures how much of a planted move it recovers under synthetic prices, so a line read with that factor is a plant-equivalent size under setting N and not a true size, and real stale-print error can differ by class and move a difference either way, more so on thinner markets, (ii) the classes are fills labelled by their fee value and are different traders, so a difference is a fact about those fills and not proof of what the hold alone costs, (iii) the holds on the dates of the span are taken from copies of the venue's documentation in the Internet Archive, dated by the pages' edit stamps, the launch time the page announced and the archive's capture times, not by a record of the venue's deployment (section 5), (iv) inside a week the verdict weights two-class minutes by fills, mostly of the largest markets, the weeks count equally, and it is no market's own verdict, (v) the spread is a proxy from trades whose level against a quoted spread was never checked, and the line is a share of that proxy bounded by the floor and the cap, (vi) the verdict covers the clipped units in usable two-class minutes. A unit with no defined reference is left out, and if missing or stale references relate to harm differently in the two classes, the sign of a difference can change, even with every week complete. (vii) one leg's cost moves the other leg's estimate. On synthetic prices in the dry run a taker-side plant moved leg M by about 0.56 of its effect on leg T, and a maker-side plant moved leg T by about -0.07 of its effect on leg M. A FAIL in both legs does not tell maker-side from taker-side cost, and a maker cost pulls leg T toward PASS. On that ratio an M FAIL beside a T PASS is not explained by this leak, which would need `h_T` of about 0.18 or more.

No figure here is the return of a trading rule. A later study of resting orders on Lighter lists every markout figure of this study as seen.

**Rule 11. The dry run on price-neutralised data, before the signature.**

1. The command `pattern` reads the span's files of every perp market with a column list that holds no `price`, no `size` and no `usdc_amount`: only `id`, `trade_type`, `market_id`, `is_maker_ask`, the clock columns, the account and order id columns and the two fee columns. A test asserts the list. The real row pattern, sides and class labels are kept. The dry run builds its own density and spread records from its synthetic prices by rules 2 and 4 (the minute and the 2,000 ms test taken on the block time, as the fold does), and never reads the real spread record or the fold. Its spread is built from prints only, while the fold also counts rows that rule 2 item 5 drops, so its eligible set can differ from the real one: the dry run reports, from the counts of the real density record, how many market-weeks are eligible in the dry run only and how many in the real record only.
2. Synthetic prices, seeded and independent of class: per market a latent value `L` in bps starts at 0 and, between consecutive prints, moves by a normal draw with variance `VOL_k^2 x seconds elapsed`, in `(x, id)` order across day files, from `numpy.random.default_rng([seed, market_id])`. The price of a print is `round(10^11 x exp((L + s x HALF_k) / 10,000))`, held as a float. The scale keeps the widest walk of setting W far above the prices where one unit is a step of 1 bp: over the 143 days from 2026-02-08 to 2026-06-30 (the files `skeleton.study_days` gives at `c36ffc2d`, the day before `SPAN_FIRST` to `HARD_LAST`, gate 272) a walk at 12 bps per root second has a standard deviation of 4.2 log units, and falls to 10^4 with probability about 0.0001 from 10^11, against about 0.006 from 10^9. So that markets differ in spread and the scaling of rule 7 is exercised, `HALF_k = HALF x (1 + (market_id mod 4))` and `VOL_k = VOL x (1 + (market_id mod 4))`. Setting N (narrow): `VOL = 1` bp per root second, `HALF = 0.3` bps. Setting W (wide): `VOL = 3`, `HALF = 2.5`. All are assumptions, not measurements.
3. NULL RUNS: seeds 1 to 20 at setting N and seeds 27 to 36 at setting W, the full pipeline of rules 3 to 9 without clause (z). Passed when, per leg, at most 2 of the 20 and at most 1 of the 10 intervals exclude zero (the chance of more is 1.3% and 2.5% when each interval misses zero 2.5% of the time, independently) and no leg reads FAIL. With exact and independent intervals the chance that a leg fails its count tolerances is about 0.037, and that one of the two legs fails them about 0.073. These figures leave out the FAIL veto, and the legs share seeds and the print pattern, so they are planning figures and not exact.
4. PLANTED MAKER RUNS, seeds 21 to 23 at setting N: for every print `j` whose maker is class `Z`, `L` of that market shifts by `s_j x 0.20 x S*_kv / S_ref` bps from clock `x_j + 100 ms` on, so the plant is the same part of every market's spread and 0.20 on the scaled values. The `S*_kv` and `S_ref` of the plant come from the spread record that the same seed gives without the plant, built in a first pass, so the size of the plant does not depend on itself. The plant is added to `L`, so the seed's draws are the same with and without it. The planted run's estimator then uses the spread and density records built from its planted prices, as the run uses the spreads of the prices it judges. `S*_kv` is that of the market-week of `x_j`. A print that is not judged (rule 2 item 2), or in a market-week with no measured spread in that record, plants nothing. Passed when leg M reads FAIL in all three. The recovery factor of leg M is the mean of `h_M / 0.20`.
5. PLANTED TAKER RUNS, seeds 24 to 26 at setting N: for every taker event `e` of class `Z`, `L` shifts by `s_e x 0.20 x S*_kv / S_ref` bps from clock `x_e - 250 ms` on (earlier than the start of every premium hold counted back from `x_e`, at most 200 ms, and inside the zero-fee hold of 300 ms, checked by `lock.hold_problems()` as `max(D_P) < 250 ms < D_Z`), with the spreads taken as in item 4 and `S*_kv` that of the market-week of `x_e`. An event that is not judged (rule 2 item 2), or in a market-week with no measured spread in that record, plants nothing. Passed when leg T reads FAIL in all three. The recovery factor of leg T is the mean of `h_T / 0.20`.
6. A leg whose recovery factor is below 0.5 is not judged: it is CANNOT BE DECIDED by clause (z), and the owner is told before signing. The factor is written into this text, with the plant-equivalent size under setting N that `LINE` then stands for (`0.10 / factor`), which is not a true size, for the pooled set and for BTC, ETH and SOL alone. The dry run also reports how far its spread proxy is from the `2 x HALF_k` it was built with, per setting, and per planted seed the planted against the unplanted `S_ref` and the median ratio of planted to unplanted `S*_kv`. It also reports, per leg and setting, the standard deviation of `U_v` across the kept weeks of each null seed and its mean over the seeds of the setting, and the power paragraph is recomputed with it before signing, labelled "synthetic, not a measurement".
7. The dry run reads no real price and has no mode that reads one.
8. If the null runs of a leg do not pass, or its planted runs do not pass while its recovery factor is 0.5 or more (a factor below 0.5 is item 6's case), the lock is not registered as written. The cause is reported to the owner, the text is changed and gated again, and the dry run is repeated with seeds that the changed text names before it runs. Every dry run, with its seeds and outcome, is listed in the registration anchor. The n-th repeat before the signature writes `horizon_zf1_dryrun_r<n>.json`, and the dry run refuses to start when the name of its record already exists in its output folder or in `scripts/research/py/records/`, so no dry-run record is overwritten.

**Rule 12. Where and how it runs.** Every check, the dry run and the run run on the research server (77.216.158.84, no key, no database access) in the research image `crypto-ops:round4-py-740e6a14` (image id `sha256:27bb2923c98398eeb136133e1ac2984bfe953c463c445158f59381ee0b384a04`), with `--network none`, `--user` of the research user, `--memory 19g` for the dry run and the run (the checks under the caps below) and `--cpuset-cpus 0-5`. The dry run ran under 19g with 2 workers: wall time 27,229 s, peak anonymous memory, sampled, 14,335,401,984 bytes, no memory event. The checks ran under these caps, from their logs: S1 8 GiB (both attempts), S2 and S3 4 GiB, S4, S5 and S8 to S11 8 GiB, S12 12 GiB and S13 8 GiB (first runs, superseded), and the reruns of S11 to S13 8 GiB, 12 GiB and 8 GiB. The package `horizon/zf1/` is bind-mounted read-only from a `git archive` of the signed commit. The only other read-only mounts are the archive folder, mounted at `/archive` in the container from the host folder `/home/smara/lighter-archive/e1-2025-01-17_2026-06-30` (the 530 day files to 2026-06-30), the fold folder with its manifest, `markets.json` and `records/`. One output folder is writable, mounted at `/out` in the container from the host folder `/home/smara/lighter-archive/e1-checks`, the same for every attempt. The command run is invoked with `--archive-root /archive` and `--output /out` and refuses any other archive root or output folder (`ARCHIVE_PATH = /archive` and `OUTPUT_PATH = /out`, paths inside the container). Every invocation of the command run whose arguments parse, a refused one included, writes a start line with its UTC time into the attempts file of the output folder it names before it opens a data file (an invocation that names another folder than the output folder is refused after that line), except that four refusals come before the start line and write nothing into the attempts file: the attempts file cannot be opened (the folder is missing or not writable, or the file is a link), its last byte cannot be checked, another invocation holds its lock (so that no line can fall between the start line and the mark of a running first run), or its last line is torn (so that no line is joined to a torn one). An invocation whose arguments do not parse, or that asks for help, writes nothing. The attempts file holds one JSON object a line. The session that starts an invocation records the host path of the output folder and the launch command in the changelog. No sandbox container mounts any of these folders. The image holds no `.git`: a clean tree is accepted only when the environment attests `HORIZON_GIT_HEAD` and `HORIZON_TREE_CLEAN=1` and no `.git` exists above the package, and the result then says "attested by environment". The command run refuses to start unless the registration anchor exists and carries the owner's signature, its lock digest equals `lock_digest()`, and every file it reads matches the file manifest, the fold manifest, the spread record and the density record. It also refuses to start when a result record exists in the output folder or in `records/`, when `horizon_zf1_result_mismatch.json` exists in `records/`, or when the attempts file, in the output folder or committed to `records/`, marks a first real run or cannot be read as JSON lines, each an object with a string `kind`, or is an empty file (the attempts file is `horizon_zf1_attempts.json` in both places). The run computes every statistic in memory and renders the result record and every line it will print as text in memory. A stop or error before the mark writes and prints no computed value: its log names the stage, the error type and, for a stop of rule 9 item 3 reached before any statistic is computed, the file or the column, never a value computed from the data. Only when every stop of rule 9 item 3 has passed, the non-finite stop included, and the rendering has succeeded does it write that mark into the attempts file, with the sha256 of the rendered result record and the UTC time at which the mark is written, and only then does it write the result record. After the mark it prints no line before the result record is written. A run that has written the mark is the first real run, also if it stops before a statistic is written. A first real run that writes no result record, or one whose bytes do not match the sha256 in the mark, is recorded by the research lead as "no result" in the changelog and, when the attempts file does not end in a torn line (judged after any removal below), in the attempts file, while no invocation of the command is alive, as the one line `{"kind": "no result"}` followed by a newline, and the study then has no verdict. An invocation that wrote its start line and stops before the mark writes an end line with its stage and error type, and after the result record is written and read back it writes a written line. Each line is written with its keys sorted, so a start line begins `{"kind": "start"`, a mark line `{"kind": "mark"`, a written line `{"kind": "written"` and an end line `{"error"`, and a mark line comes right after the start line of its own invocation. A torn last line is the bytes after the last newline of an attempts file that is not empty and does not end in a newline, or the whole file when it is not empty and holds no newline. A file that is empty or ends in a newline has no torn last line. A torn last line that comes right after a start line, and whose bytes equal the first bytes of `{"kind": "mark"` as far as both reach, is read as a mark: that run is a first real run that wrote no result, and the research lead records "no result" in the changelog and leaves the torn line in place, so that every later invocation is refused. Any other torn last line is no mark: the research lead copies its bytes and their sha256 into the changelog and, while no invocation of the command is alive, removes them, so that the file is empty or ends in a newline. Nothing is ever appended after a torn line. A record whose bytes do not match is committed as `horizon_zf1_result_mismatch.json` and never opened beyond its sha256. The first dry run's record is named `horizon_zf1_dryrun.json`, a repeat before the signature is named as rule 11 item 8 says, and none is ever named as the result. Before the signature the checks C1 to C11 are run, the fold and `markets.json` copied to the research server are checked against their anchored hashes, the check records are committed, and every bracket of this text is filled in from them. The registration anchor `scripts/research/py/records/horizon_zf1_registration.json` then holds the lock digest, the sha256 of every check record, of the density record, of the spread record, of the fold manifest, of every dry-run record and of `markets.json`, the file manifest itself (name, bytes and sha256 of every day file read, with no sha256 of the manifest as a whole), the items of rule 13 item 3, every dry run of rule 11 item 8, and the owner's signature. Once signed, `horizon/zf1/*.py`, the anchor and the ledger entry are never edited, except that the digest of an amendment the owner signs, with the sha256 of its dry-run record where it has one, is added beside the signed one. After an amendment the run requires `lock_digest()` to equal the newest signed digest. A defect found between the signature and the first real run is corrected only by an amendment the owner signs. The newest signed digest is a `lock_digest()` value. An amendment that changes code needs, before the owner signs it, an Opus code gate and, when it changes a file that the dry run imports, a repeat of the dry run with the seeds of rule 11. The repeat's record is named `horizon_zf1_dryrun_a<n>.json` for the n-th amendment and never overwrites an earlier dry-run record. A recovery factor of that repeat that differs from its filled value changes the filled value only inside that amendment. If the repeat fails item 3, 4 or 5 of rule 11, the amendment is not signed and the cause goes to the owner, whatever its recovery factor (unlike rule 11 item 8, which applies before the signature). A run that stops with an error before it has written the mark of this rule is not the first real run: it is logged, corrected (by such an amendment where code or a filled value of this text changes) and repeated, and every attempt that names the output folder and passes the four refusals before the start line is listed in its attempts file, or in the changelog when its start line was torn and removed. The run writes its result record and the attempts file into that folder, never into `records/` (mounted read-only), and the research lead commits both to `scripts/research/py/records/` (the result as `horizon_zf1_result.json`) after the run. The first run that writes the mark is the first real run. After it any change needs a new study id. The dry run reports its run time and peak memory under the memory cap. The three `horizon-f1` facts of rule 13 item 3 are read outside the container, by the session that started the run, as soon as the result is first written, and are written with the UTC time at which they were read and the sha256 in the mark into `horizon_zf1_result_f1facts.json` beside the result record, and the research lead commits it to `scripts/research/py/records/` with the result record. The result record is never edited after it is written.

**Rule 13. Relation to `horizon-f1` (binding).**

1. This study opens no file of the quote tape and no archive file dated 2026-07-01 or later, so no row of the f1 read span (from 2026-11-22) is read in either form.
2. No result of this study changes a constant, a clause, a reading or a verdict of `horizon-f1`. `FILL_DELAY_MS`, the fee-class description R8.10 and the f1 run stay as registered, whatever this study finds. The f1 run is neither cancelled nor repeated because of it.
3. This study may run as soon as it is signed, also before the owner's second f1 signature (owner decision 4). The code of `horizon/f1` other than its lock file, `readings.py` included, can still change until that signature, so a result of this study could colour a change of that code or the timing of that signature. The owner accepted that path. It is recorded, not closed:
   - the registration anchor of this study holds `lock_digest()` of `horizon/f1` and the head commit of its branch as they stand when this study is signed, and whether the f1 code signature record exists then,
   - the mark of rule 12 holds the UTC time at which it was written, right before the result record is first written, a later line of the attempts file holds the UTC time after the result record was written and read back (no such line follows a record that does not match the mark, and when that line is torn and removed its bytes are in the changelog), and the f1-facts record of rule 12, bound to the result record by the sha256 in the mark, holds the same three f1 facts read again as soon as the result was first written, with the UTC time at which they were read,
   - no request to change f1 code, or to move its second signature, cites this study. If the f1 code digest that is signed later differs from the one in this study's anchor, a note that lists the changed files is written into `horizon_zf1_result_f1note.json`, bound to the result record by the sha256 in the mark and committed to `scripts/research/py/records/` by the research lead, and the f1 lane is asked to state in its signature record that this study's result was known.
4. After the f1 run, R8.10 of f1 and leg T of this study may be laid side by side as two descriptions. Neither corrects the other.

**Rule 14. Recording** (owner decision 7). 0 trials: no rule is traded and no return of a rule is computed. The study is entered in `scripts/research/ledger.ts` as a measurement entry (`kind: 'measurement'`, `trials: 0`) in the commit that registers it. A measurement entry changes no total. The two verdicts are charged to neither the forward ceiling of 0.10 nor the sealed budget of 0.05, because no claim about a trading rule follows from them. It is also recorded by its registration anchor, its result record `scripts/research/py/records/horizon_zf1_result.json`, the records bound to it by rule 12 and rule 13 item 3, and the changelog.

**Power, with its assumptions.** The number of kept weeks `n` is 20 in each leg (the rerun of C8): a week needs both classes and 5,000 usable cells, and the judged weeks are at most 20 (rule 2 item 2). Rule 11 item 6 recomputes this paragraph at the kept weeks with the dry run's week SD before signing, labelled synthetic. The standard deviation `s` of a week value, in scaled basis points, cannot be known without the outcome and is assumed. Fill weights pull it toward what the largest markets alone would give. I take 0.10 to 0.40 as the range to plan for and show 0.80 as the bad case. Figures at 12 weeks (the floor of clause (x)) and at 20 weeks (the bound), with no autocorrelation: at `s = 0.10` a true zero reads PASS with probability 0.81 and 0.98, and a true cost of 0.15 reads FAIL with 0.96 and 0.99. At `s = 0.20`: PASS at zero 0.19 and 0.42, FAIL at a true 0.20 0.81 and 0.98. At `s = 0.40`: PASS at zero 0.04 and 0.09, FAIL at a true 0.30 0.50 and 0.82. At `s = 0.80`: PASS at zero 0.02 and 0.03, FAIL at a true 0.50 0.33 and 0.64. An autocorrelation of 0.3 between weeks widens the interval by 1.36: at `s = 0.20` PASS at zero falls to 0.09 and 0.21. A true cost exactly at the line reads FAIL with probability 0.19 at 12 weeks and 0.42 at 20 weeks when `s = 0.20`, because FAIL also needs the interval above zero and its half-width exceeds the line at these counts. Earlier drafts showed 26, 39 and 75 weeks, which cannot occur. What limits this study is validity (rule 10), the spread proxy and the spread of week values, not the number of fills. The figures are a normal approximation with a known week SD and the t quantile of the interval: `.superpowers/research/tools/sandbox-checks/e1gate_power.py` (kept in the notes repository, commit `a09ae088aea5b61f7cfdff34549a16aa1285fe90`) gives the 12-week figures, and the research lead computed the 20-week figures on 2026-12-20 with the same formula. Recomputed by rule 11 item 6 with the dry run's week SD, SYNTHETIC, NOT A MEASUREMENT: the mean week SD over the null seeds is 0.0065 (setting N) and 0.0198 (setting W) in leg M, and 0.0093 and 0.0319 in leg T, from a fifteenth to a third of the low end of the planning range. At these values a true zero reads PASS with probability 1.00 and a true cost of 0.15 reads FAIL with 1.00, at 12 and at 20 weeks, with no autocorrelation and with 0.3, and a true cost exactly at the line reads FAIL with 0.50. Synthetic prices carry none of the information that real fills carry, so these figures say only that the estimator is not the limit on synthetic data. The planning figures above remain the ones to read.

**Prediction** (registered before any run, written by the research lead on 2026-12-20 after S11 was read and before 05:07:22Z, before S12 ended (about 05:19:52Z) and before S13 started, before either record was read and before any outcome was computed, so C8 tests its first three figures. The verdict and kill line probabilities are conditional on the leg being registered and producing a result. The probabilities were set for draft 22's design (25 weeks, one 140 ms premium hold) and were not revised): BTC and ETH together hold more than half of the pooled weight `W` in each registered leg with probability 0.60, and more than 70% with 0.35. C8 strikes no leg (both keep at least 12 weeks) with probability 0.95. Leg M reads FAIL with probability 0.45, PASS 0.15, CANNOT BE DECIDED 0.40: a zero-fee resting order cannot cancel for 200 ms and a premium one can, so its fills should be the worse ones, and at most 20 weeks makes a PASS hard to reach. Leg T reads FAIL with probability 0.30, PASS 0.15, CANNOT BE DECIDED 0.55: a longer hold costs more whenever takers trade on fast information, and the composition of the classes or a low recovery factor can blur it. The approved kill line (the interval contains zero) holds in leg M with probability 0.15 and in leg T with 0.25. The dry run gives a recovery factor below 0.5 to leg M with probability 0.10 and to leg T with 0.25. No figure of S1 to S11 is predicted here, since all of them were read before this was written. Scored by the first run of C8 (on the 25 weeks of draft 22, read after this was written): BTC and ETH held more than 70% of `W` in both legs (0.968 in leg M, 0.830 in leg T), and no leg was struck. The rerun on the judged weeks of draft 23 is the score of record. Scored by the rerun of C8 (on the 20 judged weeks from 2026-02-09, read by the research lead on 2026-12-20 before 11:25:45Z, three markets ever eligible): BTC and ETH held more than half and more than 70% of `W` in both legs (0.977 in leg M, 0.965 in leg T), and no leg was struck. The first read (on the 25 weeks of draft 22, five markets ever eligible, read on 2026-12-20 before 06:15:17Z) is kept above for comparison. The prediction was written before either read. Draft 23 corrected two words of this paragraph (the cancel hold of 200 ms documented for the span, in place of 300 ms, and 20 weeks in place of 25) and changed no probability. Scored by the dry run (S15, record `8f187c71`, read by the research lead on 2026-12-20 before 20:11:43Z): no leg's recovery factor fell below 0.5 (7.01 in leg M, 4.04 in leg T)."""

# The constants of rules 2 to 11 of horizon-zf1 (lock draft 30, whose text to sign is the docstring above) and the
# brackets of its text, in one place.
#
# `estimate.py` and `skeleton.py` define no number of these rules themselves: every one comes from here. The floor, the
# cap and the line of rule 4, and the span, the spread rule and the reference symbols, are defined once, in `spread.py`
# and `data.py`, and re-exported here (a re-export is the other module's own object). A later part extends this file and
# never defines a constant a second time.
#
# THE BRACKETS are the values of the text that the lead fills from the checks C1 to C11 and the dry run before the
# signature. Each is `None` until then. `bracket_problems()` names those still `None`, and `hold_problems()` names a
# premium hold map that disagrees with rule 6 (`D_P`) and a hold of rule 10 that disagrees with the holds of rule 6.
# `hold_problems()` also names `PLANT_T_LEAD_US` when the taker plant is not between the longest premium hold and the
# zero-fee hold (rule 11 item 5, `max(D_P) < 250 ms < D_Z`). Nothing reads a bracket from this module at run time in
# Part A1a: every function that needs one takes it as an argument.
#
# IMPORTS: the standard library, `horizon.zf1.spread` and `horizon.zf1.data`, nothing else of the package.

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
from collections.abc import Mapping
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType
from typing import Any

from horizon.zf1 import data, spread

# Rule 8 item 2, the same 0.10 as rule 4 item 4.
LINE = spread.SIZE_LINE_BPS
# Rule 4 item 5, the floor and the cap of S*_kv as parts of S_ref.
FLOOR_FACTOR = spread.FLOOR_FACTOR
CAP_FACTOR = spread.CAP_FACTOR
# Rule 7 item 3, the usable cells a week needs to be kept.
MIN_CELLS_WEEK = 5_000
# Rule 9 item 1 (x), the kept weeks a leg needs.
MIN_WEEKS = 12
# Rules 5 and 6, the clip of a unit's value, `[-CLIP, CLIP]` in bps.
CLIP = 50
# Rule 7 item 4, the upper bound of r+.
R_PLUS_MAX = 0.8
# Rule 7 item 5, the family level of the two legs.
FAMILY_ALPHA = 0.05
# Rule 7 item 5, `t.ppf(1 - FAMILY_ALPHA / INTERVAL_SPLIT, n - 1)`: two sides, two legs.
INTERVAL_SPLIT = 4
# Rule 9 item 1 (y), the largest share of units with an undefined reference in a class (20%).
UNDEFINED_SHARE_MAX = Fraction(1, 5)
# Rule 9 item 1 (y), the largest gap between the two classes' shares (5 points).
UNDEFINED_GAP_MAX = Fraction(1, 20)
# Rule 9 item 1 (z) and rule 11 item 6, the smallest recovery factor of a judged leg.
RECOVERY_MIN = 0.5
# Rule 10, the width of a histogram bin in bps.
MEDIAN_BIN_BPS = Fraction(1, 100)
# Rule 7 item 7, the legs: M the maker markout, T the taker delay drift.
LEGS = ("M", "T")

# ---------------------------------------------------------------- Part A1a: rules 2 to 11

# Rule 2 item 2, the last day the study opens (re-export of `data.HARD_LAST`).
HARD_LAST = data.HARD_LAST
# Rule 2 item 3, the first millisecond that is never opened (re-export of `data.NOTHING_FROM_MS`).
NOTHING_FROM_MS = data.NOTHING_FROM_MS
# Rule 4 item 2, the minutes a market-week needs for a measured spread (re-export).
SPREAD_MIN_MINUTES = spread.SPREAD_MIN_MINUTES
# Rule 4 item 2 and rule 11 item 1, the largest gap in ms between the last buy and last sell of a minute (re-export).
MAX_TS_GAP_MS = spread.MAX_TS_GAP_MS
# Rule 4 item 3, the symbols whose median spread is S_ref (re-export).
REFERENCE_SYMBOLS = spread.REFERENCE_SYMBOLS
# Rule 2 item 6 (a), the coverage a market-week needs, exact so that the boundary at 0.80 is exact in Part A2.
COVER_MIN = Fraction(4, 5)
# Rule 4 item 1, STALE in microseconds.
STALE_US = 5_000_000
# Rule 5, H in microseconds.
H_US = 1_000_000
# Rule 7 item 1, the length of a cell's minute in microseconds.
MINUTE_US = 60_000_000
# Rule 9 item 2, two consecutive prints whose prices differ by more than this factor are counted and listed.
JUMP_FACTOR = 5
# Rule 10 (a), lock draft 13 and later: the USD amount of a print is usdc_amount / 10^6.
USD_AMOUNT_SCALE = 10**6
# Rule 3 item 1 and rule 9 item 3 (lock draft 14 and later): a print kept after the drops of rule 2 items 3 and 5 has
# its clock within six hours of its block time, else the run stops.
CLOCK_SLACK_US = 21_600_000_000
# Rule 6, the two forms of the C6 bracket: the taker event by order id, or by taker account, side and clock.
EVENT_RULES = ("order", "side")
# Rule 10, "both at 300 ms, both at 140 ms (the shortest premium hold)": leg T with both classes at one hold.
VIEW_T_HOLDS_US = (300_000, 140_000)
# Rule 10 (c), class Z at 600 ms.
Z_LONG_HOLD_US = 600_000
# Rule 10 (e), the documented taker hold of PLUS, ADV and OTHER, 300 ms. A class whose hold C10 finds different is taken
# at that hold, which need not equal D_Z: the lead then edits this value and the text together before the signature.
OTHER_CLASS_HOLD_US = 300_000
# Rule 10, the spread-free drift starts "one microsecond before the event".
DRIFT_EDGE_US = 1
# Rule 10, "Leg M at 100 ms, 5 s and 30 s".
M_VIEW_HORIZONS_US = (100_000, 5_000_000, 30_000_000)
# Rule 10, the band edges of the size cut in USD.
# CHOICE: each band is `[lower, upper)`: the text's "under 1,000" puts 1,000 in the next band, and "100,000 USD and
# above" puts 100,000 in the top band, so each band holds its lower edge.
SIZE_BANDS_USD = (1_000, 10_000, 100_000)
# Rule 10, "without 2025-10-10".
VIEW_DROPPED_DAY = dt.date(2025, 10, 10)
# Rule 10, the ten markets with the most weight.
TOP_MARKETS = 10
# Rule 10, the line in bps of the twenty markets with the most weight.
LINE_MARKETS = 20
# Rule 10, the ten largest accounts of each class.
TOP_ACCOUNTS = 10
# Rule 11 item 2, setting N (narrow) and W (wide), each `(VOL, HALF)`.
DRY_SETTINGS = {"N": (1.0, 0.3), "W": (3.0, 2.5)}
# Rule 11 item 2, `HALF_k = HALF x (1 + (market_id mod 4))` and the same for VOL.
DRY_MARKET_MOD = 4
# Rule 11 item 2, the price of a print is `round(10^11 x exp(...))`.
DRY_PRICE_SCALE = 10**11
# Rule 11 item 3, the null runs: seeds 1 to 20 at setting N and 27 to 36 at setting W.
NULL_SEEDS = {"N": tuple(range(1, 21)), "W": tuple(range(27, 37))}
# Rule 11 item 3, the most intervals that may exclude zero per setting (at most 2 of 20, at most 1 of 10).
NULL_MAX_EXCLUDING = {"N": 2, "W": 1}
# Rule 11 item 4, the planted maker runs, seeds 21 to 23 at setting N.
PLANT_M_SEEDS = (21, 22, 23)
# Rule 11 item 5, the planted taker runs, seeds 24 to 26 at setting N.
PLANT_T_SEEDS = (24, 25, 26)
# Rule 11 items 4 and 5, the plant is 0.20 on the scaled values.
PLANT_SIZE = 0.20
# Rule 11 item 4, the maker plant starts 100 ms after the print.
PLANT_M_DELAY_US = 100_000
# Rule 11 item 5 of lock draft 25, the taker plant starts 250 ms before the event: earlier than the start of every
# premium hold counted back from `x_e` (at most 200 ms) and inside the zero-fee hold of 300 ms.
PLANT_T_LEAD_US = 250_000

# ---------------------------------------------------------------- the brackets (the lead fills them before signing)

# Rule 2 item 2, `SPAN_FIRST = [a Monday, from C2]`, moved later where C10 says so (checks C2, C10).
SPAN_FIRST: dt.date | None = dt.date(2026, 2, 9)
# Rule 2 item 2, `EXCLUDED_MONTHS = [months from C4 and C7, or NONE]` (checks C4, C7). `()` is the answer NONE.
EXCLUDED_MONTHS: tuple[str, ...] | None = (
    "2025-01",
    "2025-02",
    "2025-03",
    "2025-04",
    "2025-05",
    "2025-06",
    "2025-07",
    "2025-08",
    "2025-09",
    "2025-10",
    "2025-11",
    "2025-12",
)
# Rule 3 item 1, `[transaction_time ..., from C4]`, the name of the event clock column (check C4).
CLOCK_COLUMN: str | None = "transaction_time"
# Rule 3 item 1, `[unit, from C4]`, the unit of the event clock, `us` or `ms` (check C4).
CLOCK_UNIT: str | None = "us"
# Rule 3 item 5, `[maker fee column name, C1]` (check C1).
MAKER_FEE_COLUMN: str | None = "maker_fee"
# Rule 3 item 5, `[taker fee column name, C1]` (check C1).
TAKER_FEE_COLUMN: str | None = "taker_fee"
# Rule 3 item 5, the four sets `[PREMIUM_MAKER set, C2]`, `[PREMIUM_TAKER set, C2]`, `[PLUS set, C2]` and
# `[ADV set, C2]` (check C2), as a mapping in the form of the sets file: {"maker": {"P": [...], "PLUS": [...], "ADV":
# [...]}, "taker": {...}}.
FEE_SETS: dict[str, dict[str, list[str]]] | None = {
    "maker": {"P": ["20", "28", "30", "32", "34", "36", "38", "39", "40"], "PLUS": ["50"], "ADV": ["100"]},
    "taker": {"P": ["196", "200", "210", "224", "238", "252", "266", "273", "280"], "PLUS": ["50"], "ADV": ["100"]},
}
# Rule 6, `[C6: kept as written, or market, taker account, side and x]`, one of EVENT_RULES (check C6).
TAKER_EVENT_RULE: str | None = "side"
# Rule 6, `D_Z = 300,000` microseconds as documented, `[C10: kept as documented, or the dated values C10 finds]`. Filled
# from check C10 and never defaulted: the documented value is 300_000.
D_Z: int | None = 300_000
# Rule 6 of lock draft 25, the documented taker hold in microseconds of each premium fee value, keyed by the fee key
# string of the sets file (`checks.fee_keys`): 280 -> 200 ms down to 196 -> 140 ms, and the flat fee 200 of before the
# tiers -> 150 ms. Read-only: the study never edits this map.
D_P_RULE6_US: Mapping[str, int] = MappingProxyType(
    {
        "280": 200_000,
        "273": 195_000,
        "266": 190_000,
        "252": 180_000,
        "238": 170_000,
        "224": 160_000,
        "210": 150_000,
        "196": 140_000,
        "200": 150_000,
    }
)
# Rule 6 of lock draft 25, the hold of each taker fee value of `FEE_SETS["taker"]["P"]`. Filled before signing as a
# plain dict equal to `D_P_RULE6_US` restricted to those keys, never defaulted (check C10).
D_P: dict[str, int] | None = {
    "196": 140_000,
    "200": 150_000,
    "210": 150_000,
    "224": 160_000,
    "238": 170_000,
    "252": 180_000,
    "266": 190_000,
    "273": 195_000,
    "280": 200_000,
}
# Rule 8 item 6, `[M and T, or M alone, or T alone, from C4 and C8]` (checks C4, C8).
REGISTERED_LEGS: tuple[str, ...] | None = ("M", "T")
# Rule 8 item 6, the legs that check C4 or C8 struck before the signature, each mapped to the check that struck it,
# `"C4"` or `"C8"` (checks C4, C8). Filled together with REGISTERED_LEGS: an empty mapping when no leg is struck.
STRUCK_LEGS: dict[str, str] | None = {}
# Rule 2 item 4, `NON_CRYPTO = [market ids with their symbols, from C5]` (check C5).
NON_CRYPTO: dict[int, str] | None = {
    48: "PAXG",
    92: "XAU",
    93: "XAG",
    96: "EURUSD",
    97: "GBPUSD",
    98: "USDJPY",
    99: "USDCHF",
    100: "USDCAD",
    105: "USDKRW",
    106: "AUDUSD",
    107: "NZDUSD",
    108: "HOOD",
    109: "COIN",
    110: "NVDA",
    111: "PLTR",
    112: "TSLA",
    113: "AAPL",
    114: "AMZN",
    115: "MSFT",
    116: "GOOGL",
    117: "META",
    121: "CRCL",
    122: "MSTR",
    123: "BMNR",
    128: "SPY",
    129: "QQQ",
    136: "XCU",
    137: "INTC",
    138: "AMD",
    139: "SNDK",
    140: "SAMSUNG",
    141: "HYUNDAI",
    142: "KRCOMP",
    143: "SKHYNIX",
    145: "WTI",
    146: "XPD",
    147: "XPT",
    148: "HANMI",
    150: "URA",
    151: "ASML",
    152: "DIA",
    153: "IWM",
    154: "BOTZ",
    155: "MAGS",
    156: "STRC",
    158: "NATGAS",
    159: "BRENTOIL",
    160: "HYUNDAIUSD",
    161: "SKHYNIXUSD",
    162: "SAMSUNGUSD",
    164: "MU",
    165: "ORCL",
    166: "EWY",
    167: "CRWV",
    168: "TSM",
    169: "SOXX",
    170: "WHEAT",
    173: "SPACEX",
    174: "MRVL",
    175: "CBRS",
    176: "GME",
    177: "BABA",
    178: "LITE",
    179: "TTWO",
    180: "US500",
    181: "US100",
    182: "H100",
    186: "RKLB",
    187: "DELL",
    188: "IBM",
    189: "NBIS",
    191: "NOW",
    192: "OPENAI",
    193: "ANTHROPIC",
    194: "SPCX",
    195: "DRAM",
    196: "BE",
    197: "SOXL",
    198: "USDHKD",
    199: "MINIMAX",
    200: "BYD",
    201: "TENCENT",
    202: "SMIC",
    203: "XIAOMI",
    204: "POPMART",
    205: "ZHIPU",
    206: "ARM",
    207: "AAOI",
    208: "NOK",
    209: "QCOM",
    210: "AVGO",
    211: "BB",
    216: "SKHY",
    217: "CXMT",
    218: "GEV",
    220: "UNITREE",
    222: "SOXS",
    223: "WDC",
    224: "AXTI",
    225: "KIOXIA",
    226: "KORU",
    227: "US10Y",
    228: "MRNA",
    229: "STABLECOINX",
    230: "SHEIN",
    4096: "OURA",
    4647: "TUR30",
    7829: "IREN",
    8286: "ASELS",
}
# Rule 4 item 3, `S_REF = [bps, from C11]` (check C11).
S_REF: float | None = 0.5715069191350133
# Rule 4 item 4, `SHARE = 0.10 / S_ref = [number, from C11]` (check C11).
SHARE: float | None = 0.17497600930423018
# Rule 9 item 1 (z), `RECOVERY_M = [from the dry run]` (rule 11).
RECOVERY_M: float | None = 7.010901992931987
# Rule 9 item 1 (z), `RECOVERY_T = [from the dry run]` (rule 11).
RECOVERY_T: float | None = 4.038514176111263
# Rule 9 item 1 (z), `RECOVERY_M_BES = [from the dry run]`, BTC, ETH and SOL alone (rule 11).
RECOVERY_M_BES: float | None = 7.010901992931987
# Rule 9 item 1 (z), `RECOVERY_T_BES = [from the dry run]`, BTC, ETH and SOL alone (rule 11).
RECOVERY_T_BES: float | None = 4.038514176111263
# Rule 12, `[tag and image id]`, the tag of the research image.
IMAGE_TAG: str | None = "crypto-ops:round4-py-740e6a14"
# Rule 12, `[tag and image id]`, the id of the research image.
IMAGE_ID: str | None = "sha256:27bb2923c98398eeb136133e1ac2984bfe953c463c445158f59381ee0b384a04"
# Rule 12, `--memory [cap]`.
MEMORY_CAP: str | None = "19g"
# Rule 12, the archive folder `[path]`.
ARCHIVE_PATH: str | None = "/archive"
# Rule 12, the writable output folder `[output path]`.
OUTPUT_PATH: str | None = "/out"

BRACKETS = (
    "SPAN_FIRST",
    "EXCLUDED_MONTHS",
    "CLOCK_COLUMN",
    "CLOCK_UNIT",
    "MAKER_FEE_COLUMN",
    "TAKER_FEE_COLUMN",
    "FEE_SETS",
    "TAKER_EVENT_RULE",
    "D_Z",
    "D_P",
    "REGISTERED_LEGS",
    "STRUCK_LEGS",
    "NON_CRYPTO",
    "S_REF",
    "SHARE",
    "RECOVERY_M",
    "RECOVERY_T",
    "RECOVERY_M_BES",
    "RECOVERY_T_BES",
    "IMAGE_TAG",
    "IMAGE_ID",
    "MEMORY_CAP",
    "ARCHIVE_PATH",
    "OUTPUT_PATH",
)


def _current(name: str) -> Any:
    return globals()[name]


def bracket_problems() -> tuple[str, ...]:
    """The names of the brackets whose value is still `None`, in `BRACKETS` order."""
    return tuple(name for name in BRACKETS if _current(name) is None)


def _hold_map_agrees_with_rule_6(value: object) -> bool:
    """A non-empty dict of `str` to positive `int` (a `bool` is not an int) whose every key is a key of
    `D_P_RULE6_US` and whose every value equals the value of rule 6 for that key."""
    if not isinstance(value, dict) or len(value) == 0:
        return False
    for key, hold in value.items():
        if not isinstance(key, str) or isinstance(hold, bool) or not isinstance(hold, int) or hold <= 0:
            return False
        if key not in D_P_RULE6_US or D_P_RULE6_US[key] != hold:
            return False
    return True


def hold_problems() -> tuple[str, ...]:
    """Check C10: a dated change of a hold changes "every place that states a hold". The names of the constants that no
    longer agree with the holds of rule 6, in this order:

    - `D_P`, when it is filled and is empty, or is not a dict of `str` to positive `int` (a `bool` is not an int), or
      holds a key that is not in `D_P_RULE6_US`, or a value that differs from `D_P_RULE6_US[key]`, or, once `FEE_SETS`
      is filled, its keys differ from the taker `P` keys of `FEE_SETS` (a missing taker `P` class counts as no keys).
      Rule 6: "every value of the taker set of class `P` has a hold, and no other value has one".
    - `VIEW_T_HOLDS_US`, when `D_Z` is filled, `D_P` is filled without the `"D_P"` problem and it differs from `(D_Z,
      min(D_P.values()))`: rule 10 reads leg T "with both classes at 300 ms, both at 140 ms (the shortest premium
      hold)".
    - `PLANT_T_LEAD_US`, when `D_Z` is filled and `PLANT_T_LEAD_US >= D_Z`, or `D_P` is filled without the `"D_P"`
      problem and `PLANT_T_LEAD_US <= max(D_P.values())`: rule 11 item 5 places the taker plant 250 ms before the
      event, `max(D_P) < 250 ms < D_Z`, so a plant that is not strictly between the longest premium hold and the
      zero-fee hold would put it inside a reference or after a hold has started (gate 219, answer 5; gate 274).

    `OTHER_CLASS_HOLD_US` is not compared with `D_Z`: rule 10 (e) of lock draft 25 takes each of `PLUS`, `ADV` and
    `OTHER` at 300 ms as an assumption, which need not equal `D_Z` by rule. `Z_LONG_HOLD_US` (rule 10 (c)) names no
    hold (600 ms is the fill delay of `horizon-f1`, not a hold of the venue), so it is not checked. `()` while the holds
    a check needs are `None`."""
    # CHOICE: a problem word is the name of the constant that disagrees.
    d_z, d_p, fee_sets = _current("D_Z"), _current("D_P"), _current("FEE_SETS")
    out: list[str] = []
    d_p_ok = False
    if d_p is not None:
        agrees = _hold_map_agrees_with_rule_6(d_p)
        # CHOICE: the keys are compared only when `FEE_SETS` has a mapping under "taker" whose `P` value is a list (or
        # tuple) of strings. A `FEE_SETS` of another form, or a `P` value of another form (for example a list of lists,
        # whose members would make `set()` raise a `TypeError`), is refused by `fields.parse_sets` at its own stage
        # (refusal 9 of the run), and a taker mapping with no class `P` counts as no keys (gate 275, Codex 9).
        taker = fee_sets.get("taker") if isinstance(fee_sets, dict) else None
        if agrees and isinstance(taker, dict):
            p_keys = taker.get("P", [])
            if isinstance(p_keys, list | tuple) and all(isinstance(key, str) for key in p_keys):
                agrees = set(d_p) == set(p_keys)
        if agrees:
            d_p_ok = True
        else:
            out.append("D_P")
    if d_z is not None and d_p_ok and _current("VIEW_T_HOLDS_US") != (d_z, min(d_p.values())):
        out.append("VIEW_T_HOLDS_US")
    plant = _current("PLANT_T_LEAD_US")
    if (d_z is not None and plant >= d_z) or (d_p_ok and plant <= max(d_p.values())):
        out.append("PLANT_T_LEAD_US")
    return tuple(out)


# ---------------------------------------------------------------- Part D1a: the legs, the text check and the digest

# Rule 8 item 6, the checks that can strike a leg.
STRUCK_BY_CHECKS = ("C4", "C8")


def leg_problems() -> tuple[str, ...]:
    """Rule 8 item 6: the legs of `REGISTERED_LEGS` and `STRUCK_LEGS` must agree. Each problem is a fixed text that
    names legs and checks only, in this order:

    - `REGISTERED_LEGS` filled and not a tuple of strings (a string `"MT"` would pass every other test), empty
      (`"REGISTERED_LEGS is empty"`), holding a leg that is not in `LEGS` or repeating a leg.
    - `STRUCK_LEGS` filled and not a dict of strings to strings, holding a leg that is not in `LEGS` or a check other
      than `"C4"` and `"C8"`.
    - Once both are filled and of the right form: a leg that is both registered and struck, and a leg of `LEGS` that is
      neither.

    `()` while neither is filled."""
    registered, struck = _current("REGISTERED_LEGS"), _current("STRUCK_LEGS")
    out: list[str] = []
    registered_ok = False
    if registered is not None:
        if not (isinstance(registered, tuple) and all(isinstance(leg, str) for leg in registered)):
            out.append("REGISTERED_LEGS is not a tuple of strings")
        else:
            registered_ok = True
            if len(registered) == 0:
                out.append("REGISTERED_LEGS is empty")
            if any(leg not in LEGS for leg in registered):
                out.append("REGISTERED_LEGS holds a leg that is not in LEGS")
            if len(set(registered)) != len(registered):
                out.append("REGISTERED_LEGS repeats a leg")
    struck_ok = False
    if struck is not None:
        if not (
            isinstance(struck, dict)
            and all(isinstance(leg, str) and isinstance(check, str) for leg, check in struck.items())
        ):
            out.append("STRUCK_LEGS is not a dict of strings to strings")
        else:
            struck_ok = True
            if any(leg not in LEGS for leg in struck):
                out.append("STRUCK_LEGS holds a leg that is not in LEGS")
            if any(check not in STRUCK_BY_CHECKS for check in struck.values()):
                out.append("STRUCK_LEGS names a check other than C4 or C8")
    if registered_ok and struck_ok:
        out.extend(f"leg {leg} is both registered and struck" for leg in LEGS if leg in registered and leg in struck)
        out.extend(
            f"leg {leg} is neither registered nor struck" for leg in LEGS if leg not in registered and leg not in struck
        )
    return tuple(out)


# The text to sign is the docstring of this module. `placeholder_problems` names every square bracket of it that is a
# placeholder still to fill: a bracket form that the text itself uses as notation is one of these exceptions.
_PLACEHOLDER = re.compile(r"\[[^\[\]]*\]")
_NOT_PLACEHOLDERS = frozenset({"[-CLIP, CLIP]", "[x_e - 2D, x_e - D]", "[seed, market_id]", "[-0.02, 0.08]"})
# CHOICE: `E[U_v]` (the expectation in rule 7 item 6) is the fourth exception, told from a placeholder `[U_v]` by the
# letter `E` directly before the bracket.
_EXPECTATION_FORM = "[U_v]"


def _docstring(doc: str | None) -> str:
    return (globals().get("__doc__") or "") if doc is None else doc


def placeholder_problems(doc: str | None = None) -> tuple[str, ...]:
    """Every string of the docstring (or of `doc`) that matches `\\[[^\\[\\]]*\\]`, in order of position, except five
    forms of the text that are not placeholders: `[-CLIP, CLIP]`, `[x_e - 2D, x_e - D]`, `[seed, market_id]`,
    `[-0.02, 0.08]` (the example interval of rule 8 item 1) and `[U_v]` where it is preceded by `E`. Each problem is the
    bracket string itself, which is text of the lock and holds no data. The lead fills a placeholder by writing the
    value without square brackets (a list as a plain comma list). `()` when the text holds none."""
    text = _docstring(doc)
    out: list[str] = []
    for match in _PLACEHOLDER.finditer(text):
        form = match.group(0)
        if form in _NOT_PLACEHOLDERS:
            continue
        if form == _EXPECTATION_FORM and match.start() > 0 and text[match.start() - 1] == "E":
            continue
        out.append(form)
    return tuple(out)


def lock_digest(directory: str | Path | None = None) -> str:
    """The sha256 of the code that the owner signs (rule 12 and the header of the text): for each regular `*.py` file of
    the folder (default: the folder of this file, resolved) in name order, the hash is fed the file name in UTF-8, a NUL
    byte, the file's bytes and a NUL byte, as `horizon-f1` builds its own. A file of another suffix and a sub-folder
    (one named `x.py` included) are not read. Nothing is cached."""
    folder = Path(__file__).resolve().parent if directory is None else Path(directory)
    digest = hashlib.sha256()
    for path in sorted((p for p in folder.glob("*.py") if p.is_file()), key=lambda p: p.name):
        digest.update(path.name.encode("utf-8") + b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


# ---------------------------------------------------------------- Part D1a: the registration anchor (rule 12)

# The anchor lives in `scripts/research/py/records/`. This package reads it and never writes it.
ANCHOR_NAME = "horizon_zf1_registration.json"
STUDY_ID = "horizon-zf1"
# The four sha256 fields of the anchor that name one file each (rule 12).
SHA_FIELDS = ("density_record_sha256", "spread_record_sha256", "fold_manifest_sha256", "markets_sha256")
ANCHOR_FIELDS = (
    "study_id",
    "lock_digest",
    "check_records",
    *SHA_FIELDS,
    "file_manifest",
    "f1",
    "dry_runs",
    "signature",
    "amendments",
)
_DRYRUN_STEM = "horizon_zf1_dryrun"
_HEX64 = re.compile(r"[0-9a-f]{64}")
_HEX40 = re.compile(r"[0-9a-f]{40}")


class AnchorError(data.DataError):
    """The registration anchor is absent, unreadable, malformed or disagrees with what is found. The text holds field
    names, file names, record names, check names and counts, and at most the first 12 hex characters of the sha256 of
    the code, never a value computed from the data."""


class _RepeatedKey(ValueError):
    """A JSON object of the anchor repeats a key (`json.loads` keeps the last of two equal keys silently)."""


def _object_without_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({key for key, _value in pairs}) != len(pairs):
        raise _RepeatedKey("a key is repeated")
    return dict(pairs)


def load_anchor(path: str | Path) -> dict[str, Any]:
    """Read the registration anchor (rule 12). It is one JSON object with exactly these fields, each object inside it
    with exactly the keys named, and a field or a key that is not listed is a problem too (`anchor_problems`):

    - `study_id`: `"horizon-zf1"` (rule 14).
    - `lock_digest`: 64 lowercase hex, the digest signed (rule 12).
    - `check_records`: an object, at least one entry, of the name of a committed check record (a plain file name, no
      `/`, ending in `.json`) to its sha256 (64 lowercase hex) (rule 12).
    - `density_record_sha256`, `spread_record_sha256`, `fold_manifest_sha256`, `markets_sha256`: 64 lowercase hex each.
    - `file_manifest`: a list of `{"name", "bytes", "sha256"}`, one per day file read: `name` is
      `data.archive_day_name(d)` (`date=YYYY-MM-DD.trades.parquet`), `bytes` an integer above 0 (not a bool), `sha256`
      64 lowercase hex, the names unique.
    - `f1`: `{"lock_digest": 64 hex, "head": 40 lowercase hex, "code_signature_record_exists": bool}` (rule 13 item 3).
    - `dry_runs`: a list, at least one, of `{"record", "sha256", "seeds", "outcome"}`: `record` is
      `horizon_zf1_dryrun.json` for the first entry and `horizon_zf1_dryrun_r<i>.json` for the entry at list index
      `i` (1, 2, ...), `sha256` 64 lowercase hex, `seeds` a non-empty list of integers (not bools), `outcome` `"pass"`
      or `"fail"`, where `"pass"` means item 8 of rule 11 did not apply (a recovery factor below 0.5 under item 6 is a
      pass) (rule 11 item 8).
    - `signature`: `{"date", "digest", "how"}`, non-empty strings, `digest` 64 lowercase hex (the owner's signature).
    - `amendments`: a list (may be empty) of `{"digest", "date", "reason", "how", "signature": {"date", "digest"}}` and,
      where the amendment changed a file the dry run imports, `"dryrun_record": {"name", "sha256"}` with `name` equal
      to `horizon_zf1_dryrun_a<k>.json` for the amendment at 1-based position `k` (rule 12).

    A missing anchor is an `AnchorError` with a fixed text. The file is then read through `data.resolve_metadata_file`,
    whose `DataError` on an existing path (a refused path, a link that does not resolve) propagates as it is. A file
    that cannot be read, is not UTF-8, is not JSON, repeats a key in any object or is not an object is an `AnchorError`
    with a fixed text and the exception class name only."""
    # Rule 12 of lock draft 21: the anchor holds the file manifest itself (name, bytes and sha256 of every day file
    # read), with no sha256 of the manifest as a whole.
    if not os.path.lexists(path):
        raise AnchorError("the registration anchor is absent")
    resolved = data.resolve_metadata_file(path, "registration anchor")
    try:
        obj = json.loads(resolved.read_bytes().decode("utf-8"), object_pairs_hook=_object_without_repeats)
    except _RepeatedKey:
        raise AnchorError("the registration anchor repeats a key in an object") from None
    except (OSError, ValueError, RecursionError) as exc:
        raise AnchorError(f"the registration anchor cannot be read: {type(exc).__name__}") from None
    if not isinstance(obj, dict):
        raise AnchorError("the registration anchor is not a JSON object")
    return obj


def _is_hex(value: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _is_text(value: object) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _is_int(value: object) -> bool:
    """An int that is not a bool (JSON `true` is not a count)."""
    return type(value) is int


def _plain_json_name(name: object) -> bool:
    return isinstance(name, str) and "/" not in name and name.endswith(".json") and name != ".json"


def _signature_problem(signature: object, what: str, *, with_how: bool) -> str | None:
    complete = (
        isinstance(signature, dict)
        and _is_text(signature.get("date"))
        and _is_hex(signature.get("digest"), _HEX64)
        and (not with_how or _is_text(signature.get("how")))
    )
    if complete:
        return None
    needed = "a date, a digest and a how" if with_how else "a date and a digest"
    return f"{what}: the owner's signature is missing or incomplete ({needed} are needed)"


def named_digest(anchor: Mapping[str, Any]) -> tuple[str | None, list[str]]:
    """The digest the owner's signature names, and the problems found in the signatures.

    Without an amendment it is the `digest` of the signature. It is then replaced, in list order, by the `digest` of
    each later amendment that is signed: one that has a digest, a date, a reason and a how, and whose `signature` holds
    a date and a digest equal to the amendment's own. An amendment that fails any of those is a problem and is never
    accepted, and the amendments after it are still read: an unsigned amendment in the middle does not stop a later
    signed one from being named. `None` when neither the signature nor any signed amendment names a digest (a
    missing or incomplete signature is a problem either way)."""
    problems: list[str] = []
    named: str | None = None
    signature: Any = anchor.get("signature")
    problem = _signature_problem(signature, "anchor", with_how=True)
    if problem is None:
        named = str(signature["digest"])
    else:
        problems.append(problem)
    amendments = anchor.get("amendments")
    if not isinstance(amendments, list):
        problems.append("anchor amendments is not a list")
        return named, problems
    for index, entry in enumerate(amendments, start=1):
        what = f"amendment {index}"
        if not (
            isinstance(entry, dict)
            and _is_hex(entry.get("digest"), _HEX64)
            and _is_text(entry.get("date"))
            and _is_text(entry.get("reason"))
            and _is_text(entry.get("how"))
        ):
            problems.append(f"{what}: a digest, a date, a reason and a how are required")
            continue
        sign_problem = _signature_problem(entry.get("signature"), what, with_how=False)
        if sign_problem is not None:
            problems.append(sign_problem)
            continue
        if entry["signature"]["digest"] != entry["digest"]:
            problems.append(f"{what}: the signature names another digest than the amendment")
            continue
        named = str(entry["digest"])
    return named, problems


def _keys_problems(value: object, keys: tuple[str, ...], label: str, optional: tuple[str, ...] = ()) -> list[str]:
    """The missing and the extra keys of an object that must hold exactly `keys` (and may hold `optional`)."""
    if not isinstance(value, dict):
        return [f"{label} is not an object"]
    problems = [f"{label}: the key {key} is missing" for key in keys if key not in value]
    problems += [f"{label}: the key {key} is not in the table" for key in value if key not in (*keys, *optional)]
    return problems


def _check_records_problems(records: object) -> list[str]:
    label = "anchor field check_records"
    if not isinstance(records, dict) or not records:
        return [f"{label} is not an object with at least one entry"]
    problems: list[str] = []
    for name, sha in records.items():
        if not _plain_json_name(name):
            problems.append(f"{label}: {name} is not a plain file name ending in .json")
        elif not _is_hex(sha, _HEX64):
            problems.append(f"{label}: the sha256 of {name} is not 64 lowercase hex")
    return problems


def _manifest_problems(manifest: object) -> list[str]:
    if not isinstance(manifest, list):
        return ["anchor field file_manifest is not a list"]
    problems: list[str] = []
    seen: set[str] = set()
    for index, entry in enumerate(manifest):
        label = f"anchor field file_manifest[{index}]"
        shape = _keys_problems(entry, ("name", "bytes", "sha256"), label)
        if shape:
            problems += shape
            continue
        name = entry["name"]
        if not isinstance(name, str) or name == "":
            problems.append(f"{label}: name is not a text")
        elif name in seen:
            problems.append(f"{label}: the name {name} occurs twice")
        else:
            seen.add(name)
        if not _is_int(entry["bytes"]) or entry["bytes"] <= 0:
            problems.append(f"{label}: bytes is not an integer above 0")
        if not _is_hex(entry["sha256"], _HEX64):
            problems.append(f"{label}: sha256 is not 64 lowercase hex")
    return problems


def _f1_problems(f1: object) -> list[str]:
    label = "anchor field f1"
    shape = _keys_problems(f1, ("lock_digest", "head", "code_signature_record_exists"), label)
    if shape:
        return shape
    assert isinstance(f1, dict)
    problems: list[str] = []
    if not _is_hex(f1["lock_digest"], _HEX64):
        problems.append(f"{label}: lock_digest is not 64 lowercase hex")
    if not _is_hex(f1["head"], _HEX40):
        problems.append(f"{label}: head is not 40 lowercase hex")
    if not isinstance(f1["code_signature_record_exists"], bool):
        problems.append(f"{label}: code_signature_record_exists is not a bool")
    return problems


def _repeat_record_name(index: int) -> str:
    """The record name of the entry at list index `index` of `dry_runs` (rule 11 item 8): the first dry run, then the
    n-th repeat before the signature."""
    return f"{_DRYRUN_STEM}.json" if index == 0 else f"{_DRYRUN_STEM}_r{index}.json"


def _amendment_record_name(position: int) -> str:
    """The record name of the repeat of the amendment at 1-based position `position` (rule 12)."""
    return f"{_DRYRUN_STEM}_a{position}.json"


def _dry_runs_problems(dry_runs: object) -> list[str]:
    label = "anchor field dry_runs"
    if not isinstance(dry_runs, list) or not dry_runs:
        return [f"{label} is not a list with at least one entry"]
    problems: list[str] = []
    for index, entry in enumerate(dry_runs):
        where = f"{label}[{index}]"
        shape = _keys_problems(entry, ("record", "sha256", "seeds", "outcome"), where)
        if shape:
            problems += shape
            continue
        if entry["record"] != _repeat_record_name(index):
            problems.append(f"{where}: record is not {_repeat_record_name(index)}")
        if not _is_hex(entry["sha256"], _HEX64):
            problems.append(f"{where}: sha256 is not 64 lowercase hex")
        seeds = entry["seeds"]
        if not (isinstance(seeds, list) and seeds and all(_is_int(seed) for seed in seeds)):
            problems.append(f"{where}: seeds is not a non-empty list of integers")
        if entry["outcome"] not in ("pass", "fail"):
            problems.append(f"{where}: outcome is not pass or fail")
    return problems


def _amendments_problems(amendments: object) -> list[str]:
    """The keys and the dry-run record of each amendment. Whether it is signed is `named_digest`'s business."""
    if not isinstance(amendments, list):
        return []
    problems: list[str] = []
    for position, entry in enumerate(amendments, start=1):
        label = f"anchor field amendments[{position}]"
        problems += _keys_problems(
            entry, ("digest", "date", "reason", "how", "signature"), label, optional=("dryrun_record",)
        )
        if not isinstance(entry, dict):
            continue
        if "signature" in entry:
            problems += _keys_problems(entry["signature"], ("date", "digest"), f"{label} signature")
        if "dryrun_record" in entry:
            record = entry["dryrun_record"]
            where = f"{label} dryrun_record"
            shape = _keys_problems(record, ("name", "sha256"), where)
            problems += shape
            if not shape:
                if record["name"] != _amendment_record_name(position):
                    problems.append(f"{where}: the name is not {_amendment_record_name(position)}")
                if not _is_hex(record["sha256"], _HEX64):
                    problems.append(f"{where}: sha256 is not 64 lowercase hex")
    return problems


def _schema_problems(anchor: Mapping[str, Any]) -> list[str]:
    """Each field of the table that is missing, of the wrong form, or not in the table."""
    problems = [f"anchor field {name} is missing" for name in ANCHOR_FIELDS if name not in anchor]
    problems += [f"anchor field {name} is not in the table" for name in anchor if name not in ANCHOR_FIELDS]
    for name in ("lock_digest", *SHA_FIELDS):
        if name in anchor and not _is_hex(anchor[name], _HEX64):
            problems.append(f"anchor field {name} is not 64 lowercase hex")
    if "check_records" in anchor:
        problems += _check_records_problems(anchor["check_records"])
    if "file_manifest" in anchor:
        problems += _manifest_problems(anchor["file_manifest"])
    if "f1" in anchor:
        problems += _f1_problems(anchor["f1"])
    if "dry_runs" in anchor:
        problems += _dry_runs_problems(anchor["dry_runs"])
    if "signature" in anchor:
        problems += _keys_problems(anchor["signature"], ("date", "digest", "how"), "anchor field signature")
    if "amendments" in anchor:
        problems += _amendments_problems(anchor["amendments"])
    return problems


def _manifest_of(anchor: Mapping[str, Any]) -> dict[str, tuple[int, str]]:
    """The well-formed entries of the anchor's file manifest, name to `(bytes, sha256)`, the first of a repeat."""
    out: dict[str, tuple[int, str]] = {}
    manifest = anchor.get("file_manifest")
    for entry in manifest if isinstance(manifest, list) else ():
        if (
            isinstance(entry, dict)
            and isinstance(entry.get("name"), str)
            and _is_int(entry.get("bytes"))
            and _is_hex(entry.get("sha256"), _HEX64)
            and entry["name"] not in out
        ):
            out[entry["name"]] = (entry["bytes"], entry["sha256"])
    return out


def _check_record_entries(anchor: Mapping[str, Any]) -> list[tuple[str, object]]:
    """The check records the anchor names, as `(name, sha256)`, those whose name is a plain file name."""
    records = anchor.get("check_records")
    if not isinstance(records, dict):
        return []
    return [(name, sha) for name, sha in records.items() if _plain_json_name(name)]


def _dryrun_record_entries(anchor: Mapping[str, Any]) -> list[tuple[str, object]]:
    """The dry-run records the anchor names (`dry_runs` and the amendments' `dryrun_record`), as `(name, sha256)`."""
    out: list[tuple[str, object]] = []
    dry_runs = anchor.get("dry_runs")
    for entry in dry_runs if isinstance(dry_runs, list) else ():
        if isinstance(entry, dict) and _plain_json_name(entry.get("record")):
            out.append((entry["record"], entry.get("sha256")))
    amendments = anchor.get("amendments")
    for entry in amendments if isinstance(amendments, list) else ():
        record = entry.get("dryrun_record") if isinstance(entry, dict) else None
        if isinstance(record, dict) and _plain_json_name(record.get("name")):
            out.append((record["name"], record.get("sha256")))
    return out


def _record_problems(kind: str, entries: list[tuple[str, object]], found: object) -> list[str]:
    """A line `kind` record `name` is missing or differs, for each anchor entry, against the found name-sha256 map."""
    problems: list[str] = []
    seen = found if isinstance(found, Mapping) else {}
    for name, sha in entries:
        if seen.get(name) is None:
            problems.append(f"{kind} record {name} is missing")
        elif seen[name] != sha:
            problems.append(f"{kind} record {name} differs from the anchor")
    return problems


def _manifest_found_problems(anchor: Mapping[str, Any], found: object) -> list[str]:
    """The manifest of the anchor against the day files found, name to `(bytes, sha256)` or None when missing. Names
    only: no size and no sha256 reaches a text."""
    seen = found if isinstance(found, Mapping) else {}
    registered = _manifest_of(anchor)
    problems: list[str] = []
    for name, (size, sha) in registered.items():
        if name not in seen:
            problems.append(f"day file {name} is in the anchor manifest and was not read")
        elif seen[name] is None:
            problems.append(f"day file {name} is missing")
        else:
            found_size, found_sha = seen[name]
            if found_size != size:
                problems.append(f"day file {name}: the size differs from the anchor manifest")
            if found_sha != sha:
                problems.append(f"day file {name}: the sha256 differs from the anchor manifest")
    problems += [
        f"day file {name} is read and is not in the anchor manifest" for name in seen if name not in registered
    ]
    return problems


def anchor_problems(
    anchor: Mapping[str, Any],
    *,
    digest: str,
    found: Mapping[str, Any],
    spread_values: tuple[Any, ...] | None,
) -> list[str]:
    """One line per disagreement between the anchor and what is found. An empty list means everything agrees.

    `digest` is the `lock_digest()` found. `found` maps to what was found: each of the four sha256 field names of the
    table to the sha256 of that file, `"check_records"` and `"dryrun_records"` each to a mapping from a record name to
    the sha256 of that file or None when it is not there, and `"file_manifest"` to a mapping from a day file name to
    `(bytes, sha256)` or None when the file is not there. A top-level key that `found` lacks is not compared.
    `spread_values` is `(s_ref, share, fold_manifest_sha256, markets_sha256, span_first, excluded_months)` read from the
    spread record, or None.

    The lines name fields, files, records and checks. None holds a value of the data, a size or the sha256 of a data
    file, and a sha256 that is shown is the first 12 hex characters of the code digest."""
    problems = _schema_problems(anchor)
    named, signature_problems = named_digest(anchor)
    problems += signature_problems
    if named is not None and digest != named:
        problems.append(f"the lock digest {digest[:12]} differs from the digest the owner signed, {named[:12]}")
    signature = anchor.get("signature")
    if _signature_problem(signature, "anchor", with_how=True) is None and isinstance(signature, dict):
        if anchor.get("lock_digest") != signature.get("digest"):
            problems.append("the anchor's lock_digest differs from the digest named by the owner's signature")
    for field in SHA_FIELDS:
        if field in found and anchor.get(field) != found[field]:
            problems.append(f"the anchor's {field} differs from the file found")
    if "check_records" in found:
        problems += _record_problems("check", _check_record_entries(anchor), found["check_records"])
    if "dryrun_records" in found:
        problems += _record_problems("dry-run", _dryrun_record_entries(anchor), found["dryrun_records"])
    dry_runs = anchor.get("dry_runs")
    if (
        isinstance(dry_runs, list)
        and dry_runs
        and isinstance(dry_runs[-1], dict)
        and dry_runs[-1].get("outcome") != "pass"
    ):
        problems.append("the last dry run did not pass")
    if "file_manifest" in found:
        problems += _manifest_found_problems(anchor, found["file_manifest"])
    if bracket_problems():
        problems.append(f"brackets not filled: {', '.join(bracket_problems())}")
    if placeholder_problems():
        problems.append(f"the lock text still holds placeholders: {'; '.join(placeholder_problems())}")
    if hold_problems():
        problems.append(f"holds that disagree: {', '.join(hold_problems())}")
    if leg_problems():
        problems.append(f"legs that disagree: {'; '.join(leg_problems())}")
    if spread_values is not None:
        s_ref, share, fold_sha, markets_sha, span_first, excluded = spread_values
        if _current("S_REF") is not None and _current("S_REF") != s_ref:
            problems.append("S_REF differs from the spread record")
        if _current("SHARE") is not None and _current("SHARE") != share:
            problems.append("SHARE differs from the spread record")
        if anchor.get("fold_manifest_sha256") != fold_sha:
            problems.append("the spread record's fold_manifest_sha256 differs from the anchor's")
        if anchor.get("markets_sha256") != markets_sha:
            problems.append("the spread record's markets_sha256 differs from the anchor's")
        lock_span = _current("SPAN_FIRST")
        if isinstance(lock_span, dt.date) and span_first != lock_span.isoformat():
            problems.append("the spread record's span_first differs from SPAN_FIRST")
        lock_excluded = _current("EXCLUDED_MONTHS")
        if lock_excluded is not None and sorted(excluded) != sorted(lock_excluded):
            problems.append("the spread record's excluded_months differ from EXCLUDED_MONTHS")
    if "study_id" in anchor and anchor["study_id"] != STUDY_ID:
        problems.append(f"the anchor's study_id is not {STUDY_ID}")
    span = _current("SPAN_FIRST")
    if span is not None:
        if not isinstance(span, dt.date):
            problems.append("SPAN_FIRST is not a date")
        elif span.weekday() != 0:
            problems.append("SPAN_FIRST is not a Monday")
    return problems


# Private to `check_anchor`: a class that only it can build holds what it certified.
_TOKEN = object()


class AnchorChecked:
    """What `check_anchor` certified, built by `check_anchor` alone: the constructor takes the module's private token as
    its first argument and refuses (`TypeError`) any other value. The token is not stored, so `dataclasses.replace`
    cannot copy the object, and `copy.copy`, `copy.deepcopy` and pickling raise `TypeError`. The object is frozen.

    `file_manifest` is a read-only mapping from the name of a day file to `(bytes, sha256)`, and `named_digest` is the
    newest signed digest. A passed `check_anchor` certifies rule 12's: the anchor exists and is well formed, its owner's
    signature and its newest signed amendment name the `lock_digest()` found, the four files and the records it names
    are those found, every day file of the span matches the manifest, the text holds no placeholder, every bracket is
    filled and the constants agree with the spread record.

    It does NOT certify, and Part D2 checks each: that no result record exists in the output folder or in `records/`,
    that the attempts file of neither place marks a first real run, the environment attestation of a clean tree
    (`HORIZON_GIT_HEAD` and `HORIZON_TREE_CLEAN=1`), and the fold day files (checked at read by
    `data.read_fold_day`)."""

    __slots__ = ("file_manifest", "named_digest")

    file_manifest: Mapping[str, tuple[int, str]]
    named_digest: str

    def __init__(self, token: object, file_manifest: Mapping[str, tuple[int, str]], named_digest: str) -> None:
        if token is not _TOKEN:
            raise TypeError("AnchorChecked is built by check_anchor only")
        object.__setattr__(self, "file_manifest", MappingProxyType(dict(file_manifest)))
        object.__setattr__(self, "named_digest", named_digest)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("AnchorChecked is frozen")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("AnchorChecked is frozen")

    def __copy__(self) -> AnchorChecked:
        raise TypeError("AnchorChecked cannot be copied")

    def __deepcopy__(self, memo: dict[int, Any]) -> AnchorChecked:
        raise TypeError("AnchorChecked cannot be copied")

    def __reduce_ex__(self, protocol: Any) -> Any:
        raise TypeError("AnchorChecked cannot be pickled")

    def __repr__(self) -> str:
        return f"AnchorChecked(files={len(self.file_manifest)}, named_digest={self.named_digest[:12]})"


def _spread_values(record: object) -> tuple[tuple[Any, ...] | None, list[str]]:
    """`(s_ref, share, fold_manifest_sha256, markets_sha256, span_first, excluded_months)` of a parsed spread record, or
    None with one problem per missing or mistyped field (by field name)."""
    problems: list[str] = []
    top = record if isinstance(record, dict) else {}
    arguments = top.get("arguments") if isinstance(top.get("arguments"), dict) else {}
    values: list[Any] = []
    for field in ("S_ref", "SHARE"):
        value = top.get(field)
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            problems.append(f"the spread record's {field} is missing or not a number")
        values.append(value)
    for field in ("fold_manifest_sha256", "markets_sha256"):
        value = top.get(field)
        if not _is_hex(value, _HEX64):
            problems.append(f"the spread record's {field} is missing or not 64 lowercase hex")
        values.append(value)
    span_first = arguments.get("span_first")
    if not isinstance(span_first, str):
        problems.append("the spread record's arguments.span_first is missing or not a text")
    values.append(span_first)
    excluded = arguments.get("excluded_months")
    if not (isinstance(excluded, list) and all(isinstance(month, str) for month in excluded)):
        problems.append("the spread record's arguments.excluded_months is missing or not a list of texts")
    values.append(excluded)
    return (None if problems else tuple(values)), problems


def check_anchor(
    anchor_path: str | Path,
    *,
    archive_root: str | Path,
    markets_path: str | Path,
    density_path: str | Path,
    spread_path: str | Path,
    fold_manifest_path: str | Path,
    records_dir: str | Path,
) -> AnchorChecked:
    """Rule 12: the anchor against what is found. Loads the anchor, computes `lock_digest()`, hashes the markets file,
    the density record and the fold manifest (`data.sha256_file`), reads the spread record ONCE as bytes (hashed from
    those bytes, parsed from the same bytes, the bytes and the parsed record not kept), hashes each check record and
    dry-run record that the anchor names in `records_dir` (None when the file is not there), and, when `SPAN_FIRST` is
    filled, resolves, sizes and hashes the day file of every day from the day before `SPAN_FIRST` to `HARD_LAST` (the
    range of `skeleton.study_days`, which this module cannot import). That hashes about 530 files once, the same files
    that Part D2 would hash. Then it calls `anchor_problems`, and raises `AnchorError` listing the problems, one per
    line, when there is any. A `DataError` of a `data` guard (a link that does not resolve where it should, a refused
    metadata path, a missing file to hash) propagates as it is. A spread record field that is missing or mistyped is a
    problem of the list, not an exception."""
    anchor = load_anchor(anchor_path)
    digest = lock_digest()
    spread_resolved = data.resolve_metadata_file(spread_path, "spread record")
    spread_raw = spread_resolved.read_bytes()
    found: dict[str, Any] = {
        "density_record_sha256": data.sha256_file(density_path),
        "spread_record_sha256": data.sha256_bytes(spread_raw),
        "fold_manifest_sha256": data.sha256_file(fold_manifest_path),
        "markets_sha256": data.sha256_file(markets_path),
    }
    extra: list[str] = []
    spread_values: tuple[Any, ...] | None = None
    try:
        spread_record = json.loads(spread_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        extra.append("the spread record is not valid JSON")
    else:
        spread_values, spread_problems = _spread_values(spread_record)
        extra += spread_problems
        del spread_record
    del spread_raw
    folder = Path(records_dir)
    check_found: dict[str, str | None] = {}
    for name, _sha in _check_record_entries(anchor):
        path = folder / name
        check_found[name] = data.sha256_file(path) if os.path.lexists(path) else None
    dry_found: dict[str, str | None] = {}
    for name, _sha in _dryrun_record_entries(anchor):
        path = folder / name
        dry_found[name] = data.sha256_file(path) if os.path.lexists(path) else None
    found["check_records"] = check_found
    found["dryrun_records"] = dry_found
    span_first = _current("SPAN_FIRST")
    if isinstance(span_first, dt.date):
        day_files: dict[str, tuple[int, str] | None] = {}
        for day in data.day_range(span_first - dt.timedelta(days=1), HARD_LAST):
            day_path = data.resolve_day_file(archive_root, day)
            name = data.archive_day_name(day)
            day_files[name] = None if day_path is None else (day_path.stat().st_size, data.sha256_day_file(day_path))
        found["file_manifest"] = day_files
    problems = anchor_problems(anchor, digest=digest, found=found, spread_values=spread_values) + extra
    if problems:
        raise AnchorError("\n".join(problems))
    named = named_digest(anchor)[0]
    assert named is not None
    return AnchorChecked(_TOKEN, _manifest_of(anchor), named)
