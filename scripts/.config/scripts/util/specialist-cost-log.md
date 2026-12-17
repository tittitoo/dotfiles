# Specialist day-rate cost log

Append-only record of real supplier day-rate/commissioning cost data, each entry sourced from
an actual rate card or quote (never estimated) — the evidence trail behind `mob_config.toml`'s
`[specialist.tiers.*]` block. Before this log existed, the only record of "why does Premium's
onshore sell sit at 3,200 USD" was a one-line unsourced, undated comment — this is what finally
got checked against real supplier data (2026-12-17), after a user complaint that Premium and
Super's onshore sell prices looked too close together.

**Why this exists**: so the next time a tier's sell price is questioned, the answer is "pull the
latest row for that supplier here" instead of re-opening raw email attachments from scratch.
Logged by the `specialist-rate-review` skill (hote repo, `.claude/skills/`) — run it quarterly,
or whenever a new supplier quote lands for one of the companies below.

All conversions use `mob_config.toml`'s own `[specialist.fx]` cross-rates (units per 1 SGD) —
`USD = 0.741`, `GBP = 0.583`, `EUR = 0.679`, `DKK = 5.10` — unless noted otherwise. A day rate
quoted in hours is converted using the ACTUAL blended rate for a 10-hour onshore / 12-hour
offshore day (8hr Normal Time + 2hr Overtime for onshore, since every supplier below caps
Normal Time at 8hr even though our own commercial day is 10hr) — never a flat hourly × hours
multiply, which understates cost whenever the supplier's own NT cap is under our own shift length.

| Date logged | Supplier | Tier mapping | Onshore (native → USD) | Offshore (native → USD) | Mob/Demob, combined (native → USD) | Source |
|---|---|---|---|---|---|---|
| 2026-12-17 | S3 ID | Premium | GBP 2,050/day (10hr: 8×205 + 2×246) → **USD 2,606** | GBP 2,772/day (12hr × 231) → **USD 3,523** | GBP 11,699 → **USD 14,870** | "S3 ID 2026 Standard Rates (GBP) Asia", attached to hote SQ-000153 |
| 2026-12-17 | S3 ID | Premium | — (job-specific quote, no onshore scope) | GBP 2,964/day (£35,568 ÷ 12 days) → **USD 3,766** | GBP 10,665/trip → **USD 13,554** | Venus FPSO (J12841) quote, hote SQ-000198 — close to the standard rate card above; used as a cross-check, not the primary anchor |
| 2026-12-17 | Kongsberg Maritime (Singapore office) | Super | SGD 3,458/day (10hr: 8×329 + 2×413, System Engineer) → **USD 2,561** | SGD 4,903/day (Accommodated Onboard, System Engineer) → **USD 3,632** | not stated — billed as actual travel cost + 10% admin fee, no flat fee published | "KM Singapore IntSol rates valid from 1 Jan 2023 V1.pdf", attached to a 2023 email (J12446) — **stale, due for refresh** |
| 2026-12-17 | Kongsberg Maritime (China office) | Super (cross-check) | CNY 13,294/day (10hr: 8×1282 + 2×1519, System Engineer) → **USD ~1,847** (CNY/USD ≈7.2 approximated, not in fx table) | CNY 18,205/day → **USD ~2,529** | not stated | same 2023 email, Shanghai office card — **stale** |
| 2026-12-17 | Kongsberg Maritime (Brazil office) | Super (cross-check) | BRL 8,108/day (10hr: 8×771 + 2×970, System Specialist/Expert) → **USD ~1,622** (BRL/USD ≈5.0 approximated, not in fx table) | BRL 11,445/day → **USD ~2,289** | not stated | same 2023 email, Rio office card — **stale** |
| 2026-12-17 | TMS-DK (via Trelleborg) | Standard | EUR 1,650/day flat (no onshore/offshore split) → **USD 1,801** | same (flat) | EUR 3,300 (2-day "familiarisation" mob) + EUR 4,000 flat travel/logistics = EUR 7,300 → **USD ~7,965** | Venus FPSO Berthing Aid System quote, hote SQ-000149 |
| 2026-12-17 | WG-RUP | not tier-mapped | GBP 1,750/day flat ("Worldwide and Offshore") → **USD 2,224** | same (flat) | GBP 10,500/engineer → **USD 13,346** | hote SQ-000472 / SQ-000262 (two separate quotes, identical rate — good consistency check) |
| 2026-12-17 | Ziztel | not tier-mapped (Standard-adjacent by cost) | GBP 1,500/day → **USD 1,907** | GBP 1,800/day → **USD 2,288** | GBP 3,450/engineer → **USD 4,385** | hote SQ-000397 / SQ-000216 (two separate quotes, identical rate) |
| 2026-12-17 | Navicom | not tier-mapped | — | USD 1,619/day flat ("Onboard Commissioning") | not stated | hote SQ-000481 |
| 2026-12-17 | Norbit | doesn't fit — fixed milestone/task pricing, not day-rate billing | — | — | only a $900/person/day standby rate published | hote SQ-000540 |

## Findings as of 2026-12-17 (see full discussion in chat history for the derivation)

- **Premium (S3 ID) onshore/offshore are both healthy**: ~21% and ~20% margin against real 2026
  cost. The "2,050–2,772" figure already in `mob_config.toml`'s old comment was accurate all
  along — it was being *misread* (as a min/max range for one mode) rather than what it actually
  is (onshore, then offshore).
- **Premium Mob/Demob is thin**: ~4.4% margin against the real S3 ID round-trip cost (14,870).
  Raised `mob_long` 10,500 → 12,000 SGD (one-way) to restore ~16% margin — see `mob_config.toml`'s
  own changelog comment on that line.
- **Super (Kongsberg) onshore/offshore are both healthy** (~22% and ~27%), once computed
  correctly with an 8hr-NT + 2hr-OT blended onshore day rather than a flat 8hr multiply. The
  ×1.86 offshore/onshore ratio cited in commit `4c20226` appears to have been computed with the
  flat-8hr mistake too — the real ratio from the Singapore card is closer to ×1.42. Our own ×1.5
  offshore multiplier still clears real cost, just by less than the ~24% the commit claimed.
- **Kongsberg's cost data is 2023 and unrefreshed — the biggest open gap.** No current (2026)
  Kongsberg quote with embedded service rates was found in hote; the one job-specific quote
  checked (SQ-000388, Venus FPSO) just references "Kongsberg Maritime Standard Services rates...
  given on request" with no table. Next Kongsberg SQ that lands with an actual rate card attached
  should replace this row.
- **Standard (TMS-DK/Rutter) is healthy and not touched** — ~28% onshore margin, ~49% on
  mob/demob once the real flat-travel-fee component is included alongside the "familiarisation"
  mobilisation line.
- **RUP, Ziztel, Navicom aren't part of the tier system** — logged here only because they surfaced
  during this investigation, as data points for calibrating Standard's ceiling (RUP's real day
  rate, 2,224, sits right at Standard's 2,200 cutoff — worth knowing if RUP commissioning work
  ever needs tier-classifying).
