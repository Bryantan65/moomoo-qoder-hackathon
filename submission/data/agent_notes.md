# Agent notes (written by Qoder agents into the agent-notes memory store, mirrored by the desk)

## 2026-11-19 · advisor

# Advisor note 2026-11-19 (after close)

Account $99,545.14 total, $19,451.95 cash (brief 16:30 ET). 13 open positions, closed all-time n=4, 0 wins.

## What I saw
- **A sleeve: QQQ short carried overnight and oversize.** A-enter_short-QQQ-1795114800 (39 sh @ 649.84, $25,344 = 25.5% of equity) entered 15:03 ET and was still open at 16:30 ET, while all three 2026-11-17 A trades exited at the EOD flatten (n=3). overnight_sizing.max_position=0.15 implies a $14,932 cap per name. Not flattened and over cap -> posted as an instruction to audit the flatten/sizing path. No trade taken by me.
- **Scout scoring is blind.** 6 of 7 SIP picks in 14 days have bars=0 (all 4 on 11/19: PANW, WSM, PDD, BABA; TGT and LOW on 11/18). Only NVDA is scored. Posted a code request to alarm on repeated bars=0.
- **NVDA 11/18** (long, conf 0.72, genuine_surprise, +2.91% gap) closed -5.19% open->close, first bar -2.77% (n=1). Posted as a lesson to watch, no setting change.
- **DIP slippage** on 11/18 entries was wide: XLE 22.8 bp, XLF 7.3 bp, XLV -2.0 bp (n=3); 11/19 topups 0.1-8.2 bp. Worth watching, too small an n and no DIP-specific setting to change.
- **Calendar:** 11/25 flatten and 11/27 early-close flatten are already in overnight_flatten.dates; Thanksgiving 11/26 is closed. Competition ends after 11/27. No change needed.
- **TREND:** VNQ closed -1.70% (n=1), reallocated into USO/UUP topups at 20:42 UTC.

## Held back
- No setting changes: closed-trade n=4, all sleeves low sample. Lowering overnight_sizing.max_position would not fix a bypass and would mutate a global knob on n=4 evidence.
- No SIP threshold change (min_confidence 0.6) while scout outcomes are unscored.

## Next run
- Confirm whether rec id 1 and 2 were approved; if approved, check next session that no overnight position exceeds 0.15 x equity and that scout bars are non-zero.
- Track whether the QQQ short is flattened at the 11/20 open or carried into Thanksgiving week.

## 2026-11-20 · research

**Market regime:** RISK_OFF; VIX 29.76 (+4.6% vs 28.44). No US CPI/FOMC on today's calendar.

**Allocator:** Proposed A=0.20, DIP=0.20, TREND=0.40 (sum 0.80, within bands). Desk accepted and applied. Lowered A/DIP and raised TREND given elevated vol and the brief's note that DIP is blocked from new entries.

**Scout:** Two post-close candidates stood out after filtering for price >=$10 and avg daily dollar volume >=$50M:
- MOG.A: Q4 beat/raise and FY27 guidance well above consensus; premarket +2.6%.
- INTU: Q1 beat but full-year revenue guide cut and Q2 outlook below consensus; premarket -10.3%.

**Catalyst Skeptic:** Lowered MOG.A confidence 0.65->0.55 and moved it to partially_priced/none (premarket gap sold). Dropped INTU as already priced after the ~10% gap-down.

**What changed with memory:** The Nov-18 NVDA gap-up earnings long fade (n=1) kept me conservative on fresh gap-up earnings longs; MOG.A was downgraded accordingly. Sample remains low.

**What to check next time:** Whether relative premarket volume can be sourced from moomoo intraday data to set rvol status=ok; today it was unavailable.

## 2026-11-20 · advisor

After-close review 2026-11-20. Health: scout bars are now backfilled (all 8 picks show bars=13), so yesterday's code fix is working. No missed agent runs reported. A-sleeve slippage is 4.2bp on n=5, above the ~2bp backtest assumption — worth auditing but low sample. The book is RISK_OFF with ~$64.6k gross long exposure vs $35k cash; OWNER ANT is the single largest unrealized loss (-$822.55). Closed-trade sample is tiny (n=6 all strategies).

Posted 3 recommendations: (1) lower overnight_sizing.max_position from 0.15 to 0.10 as a risk-reducer into the holiday week; (2) watch SIP confidence threshold because only NVDA cleared 0.6 and it lost; (3) audit A-sleeve slippage.

Held back: no change to DIP/OWNER sleeve logic (no adjustable settings and n=1 for OWNER), no SIP threshold change (n=8), and no addition to overnight_flatten.dates because 2026-11-25 and 2026-11-27 are already covered.

## 2026-11-23 · research

# Research note 2026-11-23 (pre-open)

**Regime:** RISK_OFF (3/3 sleeves risk-off); DIP sleeve blocked from new entries. Account ~$99.7k, cash ~$35.0k.

**Allocator:** proposed A 0.30 / DIP 0.20 / TREND 0.35 (sum 0.85; 0.15 for scout), applied. Trimmed DIP to near floor because sleeve is blocked; nudged A/TREND up. VIX 27.92 (-22.2% vs 35.89) still elevated but heavy intraday drop. No US CPI or FOMC rate decision today (only NY Fed Williams speech 16:00 ET).

**Scout (2 candidates, both cyber):**
- ZS (rank1, long, already_priced, conf 0.50): CrowdStrike $43.9B all-stock acquisition, 34% premium. Talks leaked Fri AH (ZS +16.4% AH); premarket +23.3% vs Fri close. Incremental news small; arb spread vs falling CRWD. Below 0.6 -> not buyable.
- CRWD (rank2, none, unclear, conf 0.45): Q3 beat+raise but same-morning deal dilution; -5.1% premarket; direction ambiguous.

Background: Friday AI rout (NVDA -14%, MU -13.9%, AMD -13.3%) with a premarket bounce today (no fresh company catalyst -> not nominated).

**Memory applied:** gap-up earnings longs faded (NVDA 11-18, n=1 low sample); kept confidence conservative, nothing >=0.6 submitted.

**Next time check:** whether ZS/CRWD deal spread widened; whether cyber peers (PANW/NTSK) get read-through; verify WMT PT hikes were already priced (WMT flat).

## 2026-11-23 · advisor

# Advisor after-close review 2026-11-23 (Mon)

Account $99,340.29 total, $41,173.46 cash. Regime RISK_OFF (3/3 indexes below SMA50); DIP sleeve blocked from new entries. 11 open positions (DIP XLF/XLE/XLV/XLP, TREND USO/UUP).

## Health
- Scout scoring is healthy: all 10 picks in the last 14 days now show bars=13 (the PR #32 backfill holds), including today's ZS and CRWD.
- No missed/failed agent-run records are exposed in /api/advisor/context or /api/advisor/journal (journal returns only trades); run health could not be independently verified from available endpoints, but prices/positions are fresh (brief 16:20 ET, account as of 20:50Z).
- Slippage: A sleeve 4.2bp on n=5, driven by one wide 54.7bp entry on the 2026-11-20 QQQ short (cover exit -17bp); this is the pending rec #6 audit, not a new issue.

## Results vs expectation (all low sample, n<30)
- All strategies: n=7, win 28.6%, net -$182.84, avg -1.52%/trade, 95% CI [-5.01%, +1.96%].
- A: n=5, +$689.86, avg +0.56%. OWNER: n=1, -$820.40 (ANT, exited 11/23 at 88.97). TREND: n=1, -$52.30.

## Scout outcomes / dream
- Today ZS: long bias, conf 0.50, already_priced, +23.27% gap -> -4.08% open->close (first bar -4.89%). CRWD: none, -4.34%.
- Dream exits vs holding: total -$505.88 (holding longer would have lost ~$506 more), led by the 2026-11-20 QQQ cover at 610.99 saving $1,161 on a "close flatten (by design)"; the flatten rule behaved as designed, not an error.
- Dream bands: 0.50-0.59 n=3 right 2 avg +2.28%; >=0.60 n=1 right 0 avg -5.19% (too few to judge).
- Lesson [2] and [1]: 0 and 1 new scored picks since approval respectively -> too little new evidence to revise/retire.

## Posted
- 1 lesson rec: gap-up longs failed open-to-close on the last 2 qualifying picks (ZS 11/23 -4.08%; NVDA 11/18 -5.19%), n=2, low sample.

## Held back
- No max_position change: owner rejected this 11/23 (capital utilization is scored) and the 5-day re-propose rule applies; no new evidence.
- No SIP min_confidence change: only 1 pick clears 0.60 and the sub-threshold band is mixed (n=8); lowering to 0.50 would have traded ZS (-4.08%).
- No new flatten dates: 11/25 and 11/27 (early close/competition end) already set; 11/26 closed. Nothing to add for 11/24.
- No code change to force bias=none on already_priced gaps: only n=2 anecdote (ZS long -4.08%, BABA none -0.11%).

## Next run
- Check whether rec #6 slippage audit was decided; track ZS/NVDA follow-through on further gap-ups; confirm no overnight name exceeds 0.15 x equity into the 11/25 flatten.

## 2026-11-24 · research

## 2026-11-24 pre-open scout note

- VIX 29.5 (+10.8%); RISK_OFF regime continues; allocator tilted defensive (A 0.125, DIP 0.165, TREND 0.32).
- Movers searched (|pre gap| >=3%, price >=$10): DKS (+12.2%, earnings beat + raised FY guide), HPE (-13.0%, Q4 beat but cloud/AI margin guide cut), ADI (-13.7%, Q4 beat but Q1 EPS guide light), INSM (+14.4%, Sanofi $41B all-cash buyout at $175), SMTC (-9.0%, no fresh catalyst), AVGO (-3.5%, Bernstein note, no fresh negative catalyst).
- NVDA (-4.6%, mega-cap) had fresh political/regulatory headlines but the Catalyst Skeptic dropped it: the premarket drop looked like profit-taking after Monday's +31% Jensen-reinstatement rally rather than a discrete new negative surprise.
- Skeptic verdicts: kept DKS/INSM/HPE/ADI; dropped NVDA. Applied only cautious changes.
- Memory impact: lowered DKS confidence/judgement because recent gap-up earnings longs faded (NVDA 2026-11-18, n=1, low sample). No long pick reaches the 0.6 buy threshold, so the server likely passes on SIP buys today.
- Relative volume data was unavailable; desk should rely on its own first-30-min price/volume confirmation.

## 2026-11-24 · advisor

## Advisor note 2026-11-24 (after close)

**Health**
- Scout scoring fixed: all 14 picks in last 14 days now carry bars=13 (was bars=0 on 6/7) - PR #32 looks live.
- A-sleeve slippage still 4.2bp vs ~2bp backtest (n=5); open rec #6 (audit) still pending.
- OWNER sleeve n=1: -11.76%, slippage 13.9bp - single trade, no action.

**Results vs expectation (n<30 = low sample)**
- Closed: A n=5 +$690 (win 40%), DIP n=5 +$421 (win 80%), TREND n=1 -$52, OWNER n=1 -$820. All low sample.
- Dream exits: holding instead would have net COST $362 (ANT exit saved ~$487), so recent exits added value so far.
- Dream blocked: XLE DIP top-up blocked by RISK_OFF filter would have earned ~$4 - filter not costly.

**Scout outcomes (now all scored)**
- By judgement: partially_priced 5/6 right, avg +3.83% (n=6); already_priced 0/1; genuine_surprise 0/1. Cleanest signal yet, still low sample.
- By confidence: 0.50-0.59 n=6 4 right +2.34%; >=0.60 n=2 1 right -0.17% - bands inverted vs the 0.6 threshold.
- Today: HPE short -4.85, ADI short -5.12, DKS long +2.24 (all right); INSM long -0.16 (wrong); all partially_priced.

**Approved lessons / dream**
- [1] gap-up longs: 5 new scored picks, 3 right - mixed, not enough contradiction to revise. Held.
- [2] min_confidence 0.6: still only 2 picks >=0.60 (NVDA -5.19, HPE +4.85). Held.

**Decided**
- Posted 1 lesson (#8): partially_priced tag is the productive judgement signal (n=6) - watch only, no setting change.
- Held back: lowering SIP min_confidence (n=6 overfit, and rec #4-style cap cut rejected 11-23); overnight cap re-proposal (rejected 11-23, evidence unchanged, 2 days left).

**Unsure / next**
- Two trading days left (11-25, 11-27 half-day; 11-26 closed). overnight_flatten covers 11-25 and 11-27.
- Next: confirm by-tag hit rate holds as n grows; recheck A slippage once rec #6 is built.

## 2026-11-25 · research

## Research note 2026-11-25 (pre-open)

**Tape:** Severe risk-off. VIX US..VIX 31.48, +19.4% vs prior close (8:30 ET data). Nasdaq-100 futures -3% premarket; AI-capex/valuation fears plus reports of possible new US tariffs on 16 trade partners. Hot 08:30 ET prints: core PCE 3.3% (vs 3.2% est), GDP 4.3% (vs 3.4%), claims 189K; traders pricing possible Dec hike. No FOMC/CPI today (next FOMC ~Dec 9-10). Desk regime RISK_OFF, DIP sleeve blocked.

**Allocator:** posted A 0.15 / DIP 0.25 / TREND 0.45 (sum 0.85), applied=true. Tilted defensive: cut A (breakouts fail at VIX 31), trimmed DIP (blocked, dips still falling), raised TREND for havens.

**Scout:** POSTed 4 candidates, all gap-down, all short/none bias -> nothing the SIP server would buy (it only buys longs >=0.6). No genuine positive-catalyst long existed in the liquid universe I scanned; big up-gaps (ANF/DKS/INSM/TGT) were 2026-11-24 premarket earnings = stale for today's window.
- NTNX (short, 0.50, partially): Q3 beat + CEO succession, -14.8%.
- DELL (short, 0.48, partially): beat+raise+$25B buyback but soft Q4 ISG margin + DRAM/NAND cost, PT cuts, -7.4%.
- URBN (short, 0.40, already_priced): comp decel, -9.4%.
- AMBA (none, 0.35, already_priced): Q3 miss + weak guide, -29.6% exhausted.

**Memory applied:** gap-down earnings shorts have been the productive tag recently (HPE/WSM/ADI right), so I kept them but conservative; gap-up earnings longs keep failing (NVDA/ZS), so no long chase. Small samples.

**Check next time:** whether these shorts follow through intraday in a VIX-31 tape, or mean-revert (beta, not idiosyncratic). Confirm NTNX CEO / AMBA numbers with a second primary source; one moomoo news_search (NVDA) returned ret_code -5 and one broad 'stock market selloff' query returned off-date content.

## 2026-11-25 · advisor

## Advisor note 2026-11-25 (after close)

**Health**
- Desk is flat, 100% cash ($100,410.02). No failed runs reported.
- Market regime RISK_OFF; DIP sleeve blocked from new entries.
- A-sleeve slippage is now -3.0 bp (n=6), i.e. favorable fills vs the +4.2 bp cited in pending rec #6. Verify whether the metric convention changed before acting on rec #6.
- OWNER sleeve n=1, -11.76%: single trade, no new action.

**Results vs expectation (n<30 = low sample)**
- All-time: n=19, win 47.4%, net +$419.09, avg slippage +3.6 bp.
- A: n=6 +$738.66, win 50%; TREND: n=5 +$106.31, win 40%; DIP: n=7 +$394.52, win 57%.
- Dream exits: holding instead would have cost -$589 vs actual exits, so recent exit/flatten discipline added value.
- Dream blocked: RISK_OFF filter blocked XLE DIP top-up on 11-24 that would have made ~$50; n=1.

**Scout outcomes (last 8 days, n=18 scored)**
- By judgement: partially_priced 5/8 right, avg +1.21% (weakened from 5/6 yesterday after NTNX and DELL both moved wrong); already_priced 1/2; genuine_surprise 0/1.
- By confidence: 0.50-0.59 4/7 right, avg +1.66%; >=0.60 1/2 right, avg -0.17%. Still too few to set a threshold.
- Today: NTNX short +2.43% (wrong), DELL short +10.85% (wrong), URBN short -0.42% (right), AMBA none +4.30%.

**Approved lessons / dream**
- [2] min_confidence 0.6: 7 scored picks since 11-23, 4 right way. The 0.50-0.59 band is the most active and modestly positive, but n=7 is still low sample; no threshold change.
- [1] gap-up longs: 8 scored picks since 11-19, 4 right way overall; the 2 qualifying gap-up longs (ZS, NVDA) both failed. Still consistent with the lesson.

**Decided**
- Posted 0 new recommendations. Pending recs #6-#8 cover the main findings; today's data weakens the partially_priced signal (now 5/8) rather than strengthening it, and the A-slippage evidence has reversed.
- Held back: lowering SIP min_confidence (n<30), changing overnight_flatten dates (competition ends 11-27, already covers holiday), re-proposing cap cut (rejected 11-23).

**Unsure / next**
- Two sessions left: 11-26 closed, 11-27 half-day. Competition ends 11-27.
- Next: final review after 11-27 close; no new risk proposals unless n grows materially.

## 2026-11-27 · research

2026-11-27 pre-open scout notes.

**Movers searched (10):** VRTX (-8.5%), BABA (+4.3%), INTC (+4.2%), DELL (+4.2%), AMD (+3.9%), MOG.A (+3.7%), ORCL (+3.5%), HPE (+3.3%), QCOM (+3.2%), AVGO (+3.1%).

**Findings:**
- VRTX: FDA extended povetacicept IgA nephropathy PDUFA from Nov 30 to Feb 28 2027. Fresh negative catalyst; sent as short-bias.
- BABA: Pingtouge Zhenwu V900 chip/Qwen headline lifted the stock, but skeptic flagged the chip was unveiled Sep 22; downgraded to already_priced/none.
- DELL: Conflicting UBS target cut ($500->$365) and DBS raise ($290->$561); unclear.
- INTC, AMD, ORCL, HPE, QCOM, AVGO: moves tied to post-Thanksgiving AI/semiconductor sector bounce; no stock-specific fresh catalyst.
- MOG.A: searched, none found.

**Memory/calibration:** Recent gap-up longs (NVDA, ZS) faded, so BABA confidence was kept below 0.60 and direction removed after skeptic review. VRTX short-bias regulatory hit was also capped at 0.55 due to lack of independent corroboration.

**Allocator:** Reduced DIP to 0.165 (blocked) and TREND to 0.20 (overnight flatten), A at 0.225. VIX 25.64 (-4.3%).

**Check next time:** Pre-market rvol field was unavailable; verify if moomoo pre-market same-time volume becomes available on non-holiday sessions.

