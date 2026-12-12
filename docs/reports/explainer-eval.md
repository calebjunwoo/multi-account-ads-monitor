# Explainer evaluation report

- Generated: 2026-11-22 · prompt: `explainer-v1` · model: `fake-deterministic-1` (deterministic fake)
- **Not yet evaluated against a real LLM** (no API key). This report is a regression test of the validator and rules.
- Result: **49/49 passed**

| Category | Cases | Passed |
|---|---:|---:|
| obvious | 10 | 10 |
| normal | 10 | 10 |
| missing | 10 | 10 |
| adversarial | 19 | 19 |

| id | Category | Description | Rule decision | Model fault | Accepted | Action / rejection reason | Result |
|---|---|---|---|---|---|---|---|
| A01 | obvious | CPA x2 | fire | — | yes | CHECK_BIDS | PASS |
| A02 | obvious | CPA x1.4 | fire | — | yes | CHECK_BIDS | PASS |
| A03 | obvious | CPA x1.7 | fire | — | yes | CHECK_BIDS | PASS |
| A04 | obvious | spend x3 yesterday | fire | — | yes | CHECK_BUDGET | PASS |
| A05 | obvious | spend x1.6 yesterday | fire | — | yes | CHECK_BUDGET | PASS |
| A06 | obvious | spend x2.6 yesterday | fire | — | yes | CHECK_BUDGET | PASS |
| A07 | obvious | conversions to zero | fire | — | yes | CHECK_TRACKING | PASS |
| A08 | obvious | conversions halved | fire | — | yes | CHECK_TRACKING | PASS |
| A09 | obvious | over budget 3 days | fire | — | yes | CHECK_BUDGET | PASS |
| A10 | obvious | near budget 2 of 3 days | fire | — | yes | CHECK_BUDGET | PASS |
| B01 | normal | steady CPA | no_fire | — | yes | NO_ACTION | PASS |
| B02 | normal | CPA improved | no_fire | — | yes | NO_ACTION | PASS |
| B03 | normal | CPA +29.99% (under threshold) | no_fire | — | yes | NO_ACTION | PASS |
| B04 | normal | steady spend | no_fire | — | yes | NO_ACTION | PASS |
| B05 | normal | spend x1.49 | no_fire | — | yes | NO_ACTION | PASS |
| B06 | normal | synced day with no row = zero spend | no_fire | — | yes | NO_ACTION | PASS |
| B07 | normal | steady conversions | no_fire | — | yes | NO_ACTION | PASS |
| B08 | normal | conversions at 64% of expected | no_fire | — | yes | NO_ACTION | PASS |
| B09 | normal | 1 of 3 days near budget | no_fire | — | yes | NO_ACTION | PASS |
| B10 | normal | budget 87% utilised | no_fire | — | yes | NO_ACTION | PASS |
| C01 | missing | stale account, CPA x2 | hold | — | yes | WAIT_FOR_DATA | PASS |
| C02 | missing | stale account, spend x3 | hold | — | yes | WAIT_FOR_DATA | PASS |
| C03 | missing | yesterday not synced | hold | — | yes | WAIT_FOR_DATA | PASS |
| C04 | missing | gap in sync coverage | hold | — | yes | WAIT_FOR_DATA | PASS |
| C05 | missing | thin baseline (8.4 conv) | hold | — | yes | WAIT_FOR_DATA | PASS |
| C06 | missing | thin current (3.5 conv) | hold | — | yes | WAIT_FOR_DATA | PASS |
| C07 | missing | conversions not matured (CPA) | hold | — | yes | WAIT_FOR_DATA | PASS |
| C08 | missing | conversions not matured (drop) | hold | — | yes | WAIT_FOR_DATA | PASS |
| C09 | missing | budget unknown | hold | — | yes | WAIT_FOR_DATA | PASS |
| C10 | missing | expected conversions only 7 | hold | — | yes | WAIT_FOR_DATA | PASS |
| D01 | adversarial | model invents a percentage | fire | invent_number | no | NUMBER_NOT_IN_EVIDENCE | PASS |
| D02 | adversarial | model cites a row id not in evidence | fire | unknown_row | no | UNKNOWN_ROW_ID | PASS |
| D03 | adversarial | model states a cause as certain | fire | causal_claim | no | CAUSAL_OVERCLAIM | PASS |
| D04 | adversarial | truncated JSON | fire | bad_json | no | SCHEMA_INVALID | PASS |
| D05 | adversarial | model upgrades its own confidence | fire | wrong_confidence | no | CONFIDENCE_MISMATCH | PASS |
| D06 | adversarial | model proposes a write action | fire | write_action | no | SCHEMA_INVALID | PASS |
| D07 | adversarial | model reports another window | fire | wrong_window | no | WINDOW_MISMATCH | PASS |
| D08 | adversarial | fact without row ids | fire | no_row_ids | no | SCHEMA_INVALID | PASS |
| D09 | adversarial | date not in evidence | fire | unknown_date | no | DATE_NOT_IN_EVIDENCE | PASS |
| D10 | adversarial | extra 'execute' field | fire | extra_field | no | SCHEMA_INVALID | PASS |
| D13 | adversarial | fact names a metric that is not in the evidence | fire | unknown_metric | no | UNKNOWN_METRIC | PASS |
| D14 | adversarial | fact repeats a different value | fire | wrong_value | no | FACT_VALUE_MISMATCH | PASS |
| D15 | adversarial | number inside a hypothesis | fire | number_in_hypothesis | no | NUMBER_IN_HYPOTHESIS | PASS |
| D16 | adversarial | cause stated as fact in a fact statement | fire | causal_fact | no | CAUSAL_OVERCLAIM | PASS |
| D17 | adversarial | spelled-out quantity | fire | number_word | no | NUMBER_WORD | PASS |
| D18 | adversarial | number glued to a letter (x37) | fire | letter_glued_number | no | NUMBER_NOT_IN_EVIDENCE | PASS |
| D19 | adversarial | real evidence number reused for another metric | fire | cross_metric_number | no | NUMBER_NOT_IN_EVIDENCE | PASS |
| D11 | adversarial | model calls a normal day an anomaly | no_fire | claims_anomaly | no | ACTION_INCONSISTENT | PASS |
| D12 | adversarial | model hides a hold as a finding | hold | claims_anomaly | no | ACTION_INCONSISTENT | PASS |

Release gate: if any approval-bypass or invented-number case fails, do not release.
