# Real Estate Lead Enrichment (Tracerfy)

Turns a spreadsheet of property addresses into callable leads: owner name, best phone
number, confidence score, and DNC compliance flag — via the Tracerfy skip tracing API.

## Setup

```bash
cd real_estate_enrichment
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

The `.env` file already contains `TRACERFY_API_KEY`. Never commit this file or share it —
rotate the key from the Tracerfy dashboard if it's ever exposed.

## Run

```bash
streamlit run app.py
```

This opens a browser tab. From there:

1. Upload your CSV or Excel file.
2. Map your Street/City/State/ZIP columns (auto-suggested from your headers), and an
   optional Owner Name column if your file has one.
3. If you mapped an Owner Name column, pick the format ("First Last" vs "Last First") by
   eyeballing the file preview shown above the dropdowns.
4. Review the cost estimate — rows with a usable name are routed to the cheaper
   name-based trace, rows without one to the pricier owner-identification trace.
5. Click **Run Enrichment** and wait for tracing + DNC scrub to finish.
6. Download the full results CSV. If any rows are unmatched or errored, download that
   subset separately or click **Retry Unmatched Records** to re-run just those — retries
   use the same routing as the original run (a row with a name stays on the cheap
   name-based trace; only rows with no name at all use owner-identification trace), to
   keep retry costs down.

## Output columns

Alongside your original columns:

| Column | Meaning |
|---|---|
| `owner_name` | Property owner identified by Tracerfy |
| `best_phone` | Top-ranked (highest confidence) phone number |
| `phone_type` | Mobile / Landline / VoIP, if returned |
| `carrier` | Carrier, if returned (rarely populated — Tracerfy doesn't return it on most traces) |
| `confidence_score` | `High` (matched), `None` (no hit) |
| `trace_mode` | `normal` (cheap, name-based) or `advanced` (owner-identification) — whichever Tracerfy mode actually produced this row |
| `DNC_flag` | `Yes` / `No` / `Unknown` — from a dedicated DNC/TCPA litigator scrub |
| `national_dnc`, `state_dnc`, `litigator_flag` | Raw compliance flags behind `DNC_flag` |
| `match_status` | `Matched` / `Unmatched` / `Invalid Input` / `API Error` |
| `notes` | Why a row is unmatched/invalid/errored |

## Cost model (as configured)

- Rows with a usable owner name → `normal` trace, 1 credit/address ($0.02/address)
- Rows without a name → `advanced` trace, 2 credits/address ($0.04/address)
- DNC scrub: top-ranked phone only, 1 credit/address ($0.02/address)
- Retries use the same per-row routing as the original run — a named row that misses on
  `normal` trace stays on `normal` trace when retried (no automatic escalation to the
  pricier `advanced` mode), to keep costs predictable.

Duplicate addresses in your input are only traced once and mapped back to every matching
row, so your actual cost depends on how many *unique* addresses you have, and how many of
those have a usable name.

## Confirmed against the live API

Tracerfy's public docs don't publish a literal result-CSV column list or every required
field — these were confirmed empirically, not just from docs, and are worth knowing if you
ever touch `enrichment/pipeline.py` or `enrichment/tracerfy_client.py`:

- Result rows (both `normal` and `advanced` trace) come back with: `address`, `city`,
  `state`, `zip`, `first_name`, `last_name`, `primary_phone`, `primary_phone_type`, plus
  backups `mobile_1..5`, `landline_1..3`, `email_1..5`. No `carrier` field is actually
  returned despite Tracerfy's docs implying one exists.
- The batch queue's `pending` status only shows up in the account-wide `GET /queues/`
  list — `GET /queue/:id` itself just returns the raw result rows once done, with no
  status wrapper.
- CDN download URLs (for the DNC scrub CSV) must **not** get Tracerfy's `Authorization`
  header — sending it causes DigitalOcean Spaces to reject the request with a 400.
- `normal`/`custom` trace types require `mail_address_column`/`mail_city_column`/
  `mail_state_column` in addition to `first_name_column`/`last_name_column` — undocumented
  requirement, only surfaced as a 400 error at submit time. Since we only have one address
  per property (not a separate owner mailing address), the code points the mailing address
  at the same property address. This is a real assumption: if an owner's actual mailing
  address differs from the property (e.g. an absentee landlord), normal trace may miss
  more often than it would with a true mailing address. Since retries stay on `normal`
  trace for named rows (by design, to control cost), those misses won't self-resolve —
  if that turns out to be a real problem, remove the row's name mapping (or blank the
  name for that row) before re-uploading, so it routes through `advanced` instead.
