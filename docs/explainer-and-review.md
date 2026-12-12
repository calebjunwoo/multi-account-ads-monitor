# AI explainer (W4) and proposal review flow (W5)

## Explainer: the app owns the numbers, the model owns the words

```text
anomaly.evidence_json ──build_payload──► model ──raw text──► validator ──ok──► analyses(validated) ──► proposals(draft)
     (rule output only, no campaign names)          (deterministic)  └─reject─► analyses(rejected, errors), no proposal
```

- **Input**: only the allowed keys of the rule's evidence. Untrusted text such as campaign names, search terms and URLs is
  never sent. `required_confidence` is computed by the app (fire + high + no limitations → high, fire → medium, else → low).
- **Output schema** (`explainer/schema.py`): `anomaly_id, account_id, signal, window, facts[{metric, statement, source_row_ids}],
  hypotheses, recommended_action, confidence, limitations`. Undefined fields are rejected.
  The six actions (`REVIEW_ONLY, CHECK_TRACKING, CHECK_BUDGET, CHECK_BIDS, WAIT_FOR_DATA, NO_ACTION`) are all "things to check".
  The schema has no action that changes an account.
- **Validator** (`explainer/validator.py`) rejection codes:

| Code | Meaning |
|---|---|
| `SCHEMA_INVALID` | Not JSON, or a schema mismatch (extra field, unknown action, a fact without row ids) |
| `ID_MISMATCH` / `SIGNAL_MISMATCH` / `WINDOW_MISMATCH` | A different target, rule or window from the anomaly received |
| `UNKNOWN_ROW_ID` | Cites a row id that is not in the evidence |
| `NUMBER_NOT_IN_EVIDENCE` | A number in the text cannot come from the evidence. Allowed conversions: micros → currency units, ratio → % and % change, window length in days |
| `DATE_NOT_IN_EVIDENCE` | A date that is not in the evidence |
| `CAUSAL_OVERCLAIM` / `HYPOTHESIS_NOT_HEDGED` | States a cause as certain, or a hypothesis has no hedge such as "may" or "could" |
| `CONFIDENCE_MISMATCH` | The model changed the confidence |
| `ACTION_INCONSISTENT` | fire without a check or wait / no_fire but claims an anomaly / hold without waiting or without the hold reason |

The validator accepts explanations in English or Korean; the hedge, causal and number-word lists cover both.

- **Providers**: `FakeDeterministicModel` (for development and evaluation, with fault injection) and a `LiveModelProvider`
  placeholder. The placeholder only holds a reference such as `ADS_MONITOR_LLM_API_KEY_REF` and raises
  `MODEL_NOT_CONFIGURED` (API 503) when called. The fake model cannot be used on live ad data (503).
- **Evaluation**: `.venv/bin/python scripts/run_explainer_eval.py` writes [reports/explainer-eval.md](reports/explainer-eval.md).
  The set covers anomalies, normal data and false positives, missing or late data, and malicious model output.
  **If any case fails, the test suite fails** (release gate). It has not yet been run against a real LLM.

## Proposal review state machine

```text
           submit (owner|operator)        decide (owner|reviewer, not the submitter, reason required)
 draft ─────────────────────────► pending_review ───────────────────────► approved | rejected
 needs_review ─(human note required)─►   │
   │                                     │ after expires_at
   └──────────── expired ◄───────────────┘            (approved / rejected / expired are final)
```

| Role | Request analysis | Submit | Approve / reject | View |
|---|---|---|---|---|
| owner | Yes | Yes | Yes (not their own submissions) | Yes |
| operator | Yes | Yes | No | Yes |
| reviewer | No | No | Yes | Yes |
| viewer | No | No | No | Yes |

**The database is the last line of defence** (triggers `proposals_state_machine`, `approvals_guard`).
- Disallowed transitions are blocked (for example draft → approved). Without a submitter, nothing can move to `pending_review`.
- `approved` and `rejected` need an approvals row from an owner or reviewer in the same tenant who is **not the submitter**, before expiry.
- A proposal under review cannot be edited. A proposal cannot be inserted already approved. Approvals are append-only.
- Approval is a review outcome only. `execution_requests` stays blocked by a trigger, and `/execution-requests` returns 403.

Every transition is written to `audit_events` with before and after hashes (`proposal.submitted / approved / rejected / expired`, `analysis.validated / rejected`).

API: `POST /api/v1/anomalies/{id}/analyze`, `GET /api/v1/anomalies/{id}/analyses`, `GET /api/v1/proposals?status=`,
`GET /api/v1/proposals/{id}`, `POST /api/v1/proposals/{id}/submit` `{note}`, `POST /api/v1/proposals/{id}/decision` `{verdict, reason}`.
