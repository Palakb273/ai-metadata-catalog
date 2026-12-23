# Evaluation

How well does the pipeline tag sensitive columns? Measured on labelled tables,
not eyeballed.

## Data

- **Golden set:** 66 columns in 8 tables (customers, KYC, payments, employees,
  patient visits, support tickets, web sessions, products).
- **Held-out set:** 84 columns in 12 tables from other domains (loans, telecom,
  students, shipments; then insurance claims, payroll, bank transactions,
  hotel guests, ride trips, lab results, app users, school fees). Created after
  the classify prompt was frozen and never used to change prompts or rules.
  The results below are on the first 4 tables (29 columns); the 8 added tables
  are scored in the next run.
- Synthetic values in real formats (Luhn-valid card numbers, Aadhaar and PAN
  shapes), generated with a fixed seed by `build_golden.py`. Labels follow
  [`LABELING_GUIDE.md`](LABELING_GUIDE.md), written before any results.
- Deliberate traps: card numbers in a column called `ref_no`, emails inside
  free-text `agent_notes`, PAN that is both PII and Financial.

## Metrics

**High-sensitivity recall** is the headline: of the columns that are truly
High, how many were marked High. A miss there means personal, financial or
health data is treated as safe to share. Also reported: High precision, tag
and level accuracy, data type accuracy, under/over-classification counts,
tokens, calls and wall time. Columns whose generation failed are reported
separately, never scored.

## Results: golden set, `openai/gpt-oss-120b`

| Configuration | High recall | High precision | Tag acc. | Level acc. | Type acc. | Input tokens |
|---|---|---|---|---|---|---|
| Policy prompt, masked samples, rules on (shipped) | **1.000** | 0.947 | 0.985 | 0.924 | 0.894 | 49.8k |
| Rules off | 1.000 | 0.947 | 0.985 | 0.939 | 0.909 | 46.8k |
| Raw samples (no masking) | 1.000 | 0.947 | 0.985 | 0.939 | 0.924 | 52.3k |

One run per configuration on the same day. Differences of 1-2 columns (0.015
per column) are within run-to-run variation: `visit_date` alone flipped
between runs with identical settings.

## Findings

1. **Stating the policy in the prompt fixed the dangerous misses.** A first
   run, with a prompt that named the tags but not the level rules, marked
   blood group, diagnosis and medication as Medium instead of High and city
   and pincode as Public. Adding the labelling guide's definitions to the
   prompt (no column-specific rules) brought High recall to 1.0. Because that
   prompt was written after seeing golden-set errors, the golden numbers are
   optimistic; the held-out set gives the honest estimate.
2. **Masking costs nothing measurable.** Sending only the shape of sample
   values ("Aaaa Aaaaaa") kept every metric within noise of raw values, with
   about 5% fewer input tokens. No personal data needs to reach the provider.
3. **The rule layer added no measurable accuracy here**: the model already
   agreed with every confident detector. It stays as a cheap safety net
   against prompt regressions or model changes.
4. **Remaining errors are consistent judgement calls**, not noise: IFSC code
   (labelled Financial/Medium, predicted Public/Low), consultation fee and free-text
   agent notes (one level too high).

## Held-out set

29 columns the prompt was never tuned on, `gpt-oss-120b`, shipped configuration:

| Run | High recall | High precision | Tag acc. | Level acc. | Misses |
|---|---|---|---|---|---|
| `holdout` | **1.000** | 0.917 | 1.000 | 0.931 | `loan_amount` one level high, `cgpa` one level low |
| `holdout-corrections-0.82` (no examples matched, so effectively a second baseline) | 0.909 | 1.000 | 1.000 | 0.897 | `cibil_score` rated Medium instead of High, `cgpa`, `roll_no` |

The same configuration gave High recall of 1.0 in one run and 0.909 in the next:
**`cibil_score` (a credit score) flips between High and Medium.** That is the
honest headline: High recall on unseen tables is 0.91-1.0, with one borderline
column. No detector can catch it (a credit score is just a number), so it is a
case for the review queue, not for another prompt tweak. Repeated runs to
report a proper mean and spread are the next step.

## Model routing

`--routing escalate`: `gpt-oss-20b` classifies first and reports its
confidence; columns it is unsure about, or rates below a confident PII
detector, go to `gpt-oss-120b`. Golden set:

| Configuration | High recall | High precision | Tag acc. | Level acc. | Large-model tokens |
|---|---|---|---|---|---|
| Large model only (shipped) | 1.000 | 0.947 | 0.985 | 0.924 | ~70k |
| Routing (13.6% of columns escalated) | **1.000** | 0.857 | 0.955 | 0.924 | ~5k |

Routing kept every High column, used about 93% fewer large-model tokens, and
made errors only in the safe direction: five columns rated too high
(`emp_code` and `manager_emp_code` as PII/High, `mrp` as Financial/Medium).
On a free tier with a per-model daily budget, that trade is worth taking;
the cost is more false alarms for reviewers. Production still defaults to
`ROUTING=off`; turning it on is one environment variable.

## Review corrections

Does a steward's correction help on similar columns later? Simulated with
`--corrections policy-prompt`: each of the 5 golden-set errors, corrected to its
label, is stored as a review decision and retrieved as a few-shot example.

**First run (similarity threshold 0.6): every held-out column received
examples, though none is the same kind of column as any correction.** The
embedding scores unrelated short column descriptions at 0.72-0.80, so the old
threshold let everything through. The effect was visible:
`activation_date` and `delivered_at` were rated Medium, copying the
`visit_date` correction, and were rated Low in the runs without examples.

Calibration on hand-made pairs: same-kind columns (`ifsc_code` / `bank_ifsc`,
`unit_cost` / `purchase_cost`, ...) scored 0.83-0.90; different kinds
(`ifsc_code` / `applicant_pan`, `unit_cost` / `weight_kg`, ...) scored 0.72-0.78.
The threshold is now **0.82**, and the rerun used no examples, as it should
on tables with no matching corrections.

Not yet measured: the gain when a genuinely similar column does appear. That
needs a held-out table that shares column kinds with the corrections; the
in-app check (`bank_ifsc` after correcting `ifsc_code`) matched the correction,
but so did users with no corrections, so it proves the mechanism, not a gain.

## CI gate

`.github/workflows/eval.yml` runs the real pipeline on `kyc_records`,
`patient_visits` and `payments` (25 columns, 10 of them High: government IDs,
health data, card numbers hidden in `ref_no`) whenever the prompts, rules or
pipeline change. It fails the build if any High column is missed or any column
fails to generate. About 10 requests on the evaluation account per run.

- High recall on these tables was 1.0 in every run so far, so the threshold is
  1.0: missing one High column is the regression the gate exists to catch.
- A used-up daily quota is reported as a warning ("not measured"), not as a
  pass or a failure.
- It needs a repository secret named `EVAL_GROQ_API_KEY`; without it (and on
  pull requests from forks) the gate is skipped with a warning.

## Running

```bash
cd backend
python ../eval/run_eval.py --name my-run                 # golden set
python ../eval/run_eval.py --set holdout --name holdout  # held-out set
python ../eval/run_eval.py --rules off --name no-rules   # ablations
python ../eval/run_eval.py --routing escalate --name routing  # small model first, large for uncertain columns
python ../eval/run_eval.py --set holdout --corrections policy-prompt --name holdout-corrections  # golden errors as stored corrections
python ../eval/run_eval.py --name ci --tables kyc_records patient_visits payments --min-high-recall 1.0 --max-failed 0  # the CI gate
```

Needs `EVAL_GROQ_API_KEY` in `backend/.env`: a separate Groq account, so
evaluation never spends the live demo's quota. A full golden run is about 27
calls and 70k tokens; the free tier allows roughly three per day.
