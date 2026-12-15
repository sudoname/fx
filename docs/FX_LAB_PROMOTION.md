# FX lab → live promotion gate

The lab (docs/FX_LAB.md) is shadow-only and never sends orders. This document
defines the one path from a lab result to real money. Nothing is automatic:
every step below is a deliberate human decision recorded in git.

## What counts as proven edge

A strategy/exit arm in a pair's cohort qualifies only when ALL of these hold,
read from the sealed cohort's `report.json` (never from train/validation):

1. **Holdout closed.** The cohort's 28-day holdout phase has ended
   (`phase == "holdout"` and cohort no longer sealed-pending, i.e. 56+ days
   since cohort start). No claims from a holdout still in progress.
2. **Clean data.** `gaps == 0` and `unresolved == 0` for the holdout segment,
   and the arm's `comparison.status == "estimated"` (not `incomplete` or
   `underpowered`). This already enforces ≥30 trades per arm and ≥20 paired
   days per the registered protocol.
3. **Beats its matched random control.** `comparison.p_adj < 0.05` (already
   Bonferroni-corrected over the 105 primary comparisons) AND
   `comparison.lower > 0` (bootstrap lower bound on daily advantage positive).
   Only the primary 15-minute exit comparisons count; other exits are
   exploratory and can motivate a NEW registered cohort, not promotion.
4. **Economically meaningful.** Net of recorded spread, slippage model and
   financing, holdout expectancy covers at least 2x the live round-trip cost
   estimate from the practice comparator (`practice.*.mean_slippage_pips`).
   An edge that only exists at 0-slippage is not an edge.
5. **Survives a second cohort.** The same arm must qualify (criteria 1–4) in a
   second, later cohort for the same pair before any live capital. One sealed
   holdout is a candidate, not a result.

## What promotion actually means

There is no live order path in this codebase today (`fx_lab.py` never imports
an order sender; `oracle_fx` only has the practice host). Promotion therefore
requires, in order:

1. A short written decision memo committed to `docs/decisions/` naming the
   pair, strategy, exit, both cohort IDs, and the report.json snapshots
   (commit the two report.json files alongside the memo).
2. A code change, reviewed as a PR, adding the strategy to the guarded
   incumbent bot (`bot.py`) — inheriting its kill switch, reconciliation,
   position caps and guardrails — still pointed at the **practice** account.
3. ≥14 calendar days running on practice with fills compared against the lab's
   assumptions (slippage, latency) via the comparator. Abort if realized
   slippage exceeds the lab's cost assumption.
4. Only then: a separate PR switching the host to live, with position size
   capped at 1,000 units and a hard daily-loss kill switch, reviewed again.

## Standing rules

- Never tune a strategy and keep its cohort. Any parameter change = new cohort,
  clock restarts.
- The lab environment stays frozen for the life of a cohort (same venv, same
  requirements-fx-lab.txt pins).
- Failed candidates are recorded in the same `docs/decisions/` folder. Silence
  about failures invalidates the multiple-comparison correction.
- Demotion is cheap: any live strategy that breaches its kill switch or whose
  30-day live expectancy drops below zero goes back to practice immediately,
  no memo needed.

## Where to look

- Lab dashboard/report: `/var/lib/fx-lab/data/dashboard/` on the server
  (private; never served publicly).
- Status line: `scripts/bots_status.py` (fx-lab row shows phase per pair,
  gaps/unresolved and feed freshness).
- Collector service: `deploy/fx-lab.service` (watch mode, 1-minute cadence,
  publishes every 15 minutes).
