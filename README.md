# SR Report Generator — Product Ops (v2)

Payment success-rate (SR) analysis for Cashfree transaction data: the standard Excel reports you
already use, plus automatic root-cause analysis, interactive exploration, period comparison,
hour-level incident detection and a direct Metabase connection.

## Run it

```bash
pip install -r requirements.txt
streamlit run app.py
```

Data sources (sidebar):

| Source | When to use |
|---|---|
| **Upload CSV** | Same as before: export question 23625 from Metabase, upload one or more CSVs. |
| **Metabase (on VPN)** | Run the app **on your laptop while on the Cashfree network**. Enter your Metabase session id or API key, dates, optional MIDs/modes, and pull. Nothing is saved except a cache of query results in `~/.srlab_cache`. Streamlit Community Cloud cannot reach metabase.cashfree.com, so this source only works locally. |
| **Demo (synthetic data)** | Planted incident (PG_BETA UPI collect fails 14:00–19:00 on the last full day, card share rises). Use it to try every tab. |

You can also set `METABASE_SESSION` or `METABASE_API_KEY` (and `METABASE_URL`) as environment variables.

### Why the Metabase pull is aggregated

A single large merchant can exceed **1,048,575 rows per day**, which is Metabase's export cap. Exports
that hit the cap are silently truncated (verified: one MID on 27 Oct 2026 had 1,448,300 transactions,
but the CSV export stopped at 1,048,575). The default pull runs
[`srlab/sources/sr_aggregated.sql`](srlab/sources/sr_aggregated.sql) in Redshift and returns one row
per hour × MID × status × mode × PG × bank × card attributes × UPI handle × error × amount bucket,
with a `cnt`. The same merchant-day comes back as ~7.5k rows in about 7 seconds. Any chunk that still
hits the cap is split in half and re-run automatically. Raw VPAs never leave the warehouse; only the
handle after `@` is returned. The engine treats aggregated and transaction-level data identically
(this is covered by tests).

## Merchant SR Report (new, first tab)

The team flow is: open [question 23625](https://metabase.cashfree.com/question/23625-sr-report-data), enter MID(s),
start and end date (both inclusive) and modes, **download CSV**, upload it here, open **📑 Merchant SR Report**, click
**Build merchant report**.

The query ([`srlab/sources/sr_report_card.sql`](srlab/sources/sr_report_card.sql)) is aggregated per day in Redshift (a
month for a large MID is ~30k rows, 5 MB, 20-80 s) and returns:

- merchant rows (`row_type = MERCHANT`): day × status × mode × PG × bank × card network/country × **UPI flow
  (intent/collect)** × **UPI app** × **remitter bank** × error (txmsg, PG error code, mapped reason and source) ×
  amount band, with `cnt`
- MCC peer rows (`row_type = MCC_PEERS`): every other merchant with the same MCC, same dates and modes, daily, for
  the **MCC Avg SR** sheet

The workbook has the same layout for UPI, Credit Card, Debit Card, Prepaid Card and Net Banking:

| Sheet | What is in it |
|---|---|
| Summary | SR and SR excl. user drops per mode vs MCC average, with a one-line reading |
| One sheet per mode | Key takeaways · 1 top-level view · 2 daily (and weekly) trend · 3 flow / type split (UPI flow overall + UPI app table; card network + domestic/international) · 4 PG-wise SR · 5 bank SR (UPI remitter bank, card issuer, NB bank) · 6 amount bands · 7 payment failure analysis (reason, bank message, what it means, attempts, share, whose side, suggestion) |
| MCC Avg SR | merchant vs MCC peers by mode, mode × PG (same PG), UPI flow, card network, and daily |

Every table has a "What it means / suggestion" column. Suggestions are generic and soft ("may improve SR, to be
confirmed after a trial") so the file can be shared; tick "Share with merchant" to drop PG sections.
Failure explanations live in [`srlab/failure_reasons.py`](srlab/failure_reasons.py) (NPCI codes v2.4.10 and the
pgerrorcodes reasons for cards and net banking). If "Other / unmapped failure" gets large, add the code there.

## Tabs

- **🔎 Investigate**: pick two periods (presets or custom). You get:
  - the SR change split into **mix** (traffic moved toward lower- or higher-SR segments) vs **performance** (segments themselves got worse or better). The split is exact: segment impacts add up to the total change.
  - an automatic **drill-down** (for example PG → mode → sub-category) with significance tests
  - **hotspots** across single dimensions and pairs, with false-discovery control and High/Medium confidence labels
  - **outcome shift** (issuer/bank, customer, technical, user-dropped…), plus error codes that moved
  - **hour-level incidents**, with estimated missed successes
  - **volume drivers**
  - a plain-English summary and Excel/Markdown export
- **📈 Explore**: any 1–3 dimensions, a trend chart at day/hour/week/month/hour-of-day grain, and an hour × day SR heatmap.
- **⚖️ Compare**: period A vs B by any dimensions, with an impact waterfall and significance flags.
- **🚨 Anomalies**: each hour (or day) compared with the same hour on the previous N days; flags SR drops and volume collapses and groups them into incidents.
- **📊 Report Generator**: same workbooks and controls as before (Overview/Daily/Weekly/Monthly/Hourly, share-with-merchant). New: platform-level option, failure sheets by category and PG error code, and a "Days in data" column for partial weeks and months.
- **🔍 Insights & RCA / 📝 Smart Summary (classic)**: the original tabs, unchanged (transaction-level data only).
- **🧪 Data quality**: rows excluded and why, duplicates, partial last day, daily volume, status mix, and unclassified failure messages.

## Metric definitions (`srlab/metrics.py`)

| Metric | Definition |
|---|---|
| Volume | transaction attempts (rows, or the sum of `cnt` for aggregated data) |
| SR (%) | SUCCESS / Volume |
| SR without User Drops (%) | SUCCESS / (Volume − USER_DROPPED) |
| Failure rate (%) | FAILED / Volume |
| GMV | sum of amount for SUCCESS |
| Impact (pp) | a segment's contribution to the overall SR change = mix effect + rate effect |

## Fixes compared with v1

- **Week labels:** Sunday transactions sat in a week labelled as ending the day before. Weeks are now Monday–Sunday and the label matches.
- **Week/Month order:** periods are ordered by date, so week-over-week and month-over-month deltas compare with the period just before (or blank when the segment didn't exist).
- **GMV precision:** amounts are Float64 (Float32 lost precision on crore-scale sums).
- **Dropped rows:** rows with unreadable timestamps and duplicate transaction IDs are now reported, not dropped silently.
- **Cards with no country:** `UNKNOWN` everywhere (previously IPG in one column and OTHER in another). Card-only attributes are blank for non-card traffic.
- **UPI variants:** `SBC_UPI`, `SBC_UPI_PPI` and similar are treated as UPI.
- **Partial last day:** detected, and excluded from day comparisons by default.
- **RCA:** uses volume-aware impact and significance tests, so tiny segments no longer dominate.

Numbers on unchanged sheets match v1 exactly (`tests/test_legacy_parity.py`).

## Things to know

- **Failure taxonomy** (`srlab/taxonomy.py`): keyword rules are a starting point. Check *Data quality → Unclassified failures* and extend `RULES`.
- **Timezone:** Metabase reports UTC, but hourly volumes suggest `txtime` is stored in IST. The app shows times exactly as stored (same as Metabase).
- **`sessionid`** in question 23625 is not a payment session (it contains values like `127.0.0.1`), so there is no order-level SR yet. Adding an order or reference id to the query would enable it.
- **Data governance:** the hosted app runs on Streamlit Community Cloud, outside Cashfree infrastructure. Uploading transaction data there should be checked with your security team. Running locally avoids this.

## Code layout

```
app.py                      Streamlit shell
srlab/data.py               load, clean, enrich, data-quality report
srlab/metrics.py            metric definitions
srlab/taxonomy.py           failure categories
srlab/analysis/compare.py   period comparison + mix/rate decomposition + significance
srlab/analysis/drivers.py   drill-down, hotspots, outcome shift
srlab/analysis/anomaly.py   hourly/daily baselines and incidents
srlab/analysis/narrative.py plain-English summary
srlab/reports/excel.py      standard workbooks
srlab/sources/metabase.py   Metabase connector (+ sr_aggregated.sql)
srlab/ui/                   Streamlit tabs
srlab/demo.py               synthetic data with planted incidents
tests/                      46 tests: planted-incident recovery, exact decomposition, v1 parity,
                            aggregated == transaction-level, connector (mocked), headless app run
```

Run tests with `pytest -q`.
