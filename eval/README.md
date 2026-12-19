# Evaluation

How well does the pipeline tag sensitive columns? Measured on labelled tables,
not eyeballed.

## Data

- **Golden set:** 66 columns in 8 tables (customers, KYC, payments, employees,
  patient visits, support tickets, web sessions, products).
- **Held-out set:** 29 columns in 4 tables from other domains (loans, telecom,
  students, shipments). It was created after the classify prompt was frozen
  and is never used to change prompts or rules.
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

## Model routing

Pending measurement. With `--routing escalate`, `gpt-oss-20b` classifies first
and reports its confidence; columns it is unsure about, or rates below a
confident PII detector, are re-classified by `gpt-oss-120b`. Descriptions and
review use the small model. Production keeps routing off until this run shows
it preserves High recall.

## Held-out set

Pending: the run hit the evaluation account's daily token limit. It will be
added here after the next run.

## Running

```bash
cd backend
python ../eval/run_eval.py --name my-run                 # golden set
python ../eval/run_eval.py --set holdout --name holdout  # held-out set
python ../eval/run_eval.py --rules off --name no-rules   # ablations
python ../eval/run_eval.py --routing escalate --name routing  # small model first, large for uncertain columns
```

Needs `EVAL_GROQ_API_KEY` in `backend/.env`: a separate Groq account, so
evaluation never spends the live demo's quota. A full golden run is about 27
calls and 70k tokens; the free tier allows roughly three per day.
