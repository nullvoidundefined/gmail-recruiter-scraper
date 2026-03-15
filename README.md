# Gmail Recruiter Parser

Searches your Gmail inbox for recruiter emails, caches them locally, and
extracts contact information — without hitting the Gmail API on every run.

## How it works

```
download_emails  →  out/emails.json  →  parse_recruiters  →  out/recruiters.json
                          ↑
                   update_emails (incremental)
```

1. **Download once** — fetch all matching emails to `out/emails.json`
2. **Validate** — check the cache is well-formed
3. **Parse** — extract recruiter contacts from the cache (no API calls)
4. **Update** — periodically append new emails to the cache
5. **Iterate** — re-run parse any time you tune keywords (instant, no API)

---

## Project structure

```
├── config.toml                         # Scoring keywords, exclusions, thresholds
├── credentials.json                    # OAuth credentials (not committed)
├── token.json                          # OAuth token cache (not committed)
├── pyproject.toml                      # Pytest config
├── requirements.txt
├── out/                                # Generated output (git-ignored)
│   ├── emails.json
│   └── recruiters.json
└── src/
    ├── conftest.py                     # Shared test fixtures
    ├── email_utils/
    │   ├── __init__.py                 # Gmail auth, parsing, atomic writes
    │   └── test_email_utils.py
    ├── download_emails/
    │   ├── __init__.py                 # Bulk-download → out/emails.json
    │   ├── __main__.py                 # CLI entry point
    │   └── test_download_emails.py
    ├── parse_recruiters/
    │   ├── __init__.py                 # Score & extract → out/recruiters.json
    │   ├── __main__.py
    │   └── test_parse_recruiters.py
    ├── update_emails/
    │   ├── __init__.py                 # Incremental fetch, append to cache
    │   ├── __main__.py
    │   └── test_update_emails.py
    └── validate_emails/
        ├── __init__.py                 # Integrity check on emails.json
        ├── __main__.py
        └── test_validate_emails.py
```

---

## Setup

### 1. Install dependencies

Use a virtual environment (recommended on macOS with Homebrew Python):

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Python 3.8+ required. Python 3.11+ is recommended (uses built-in `tomllib`).

### 2. Set up Gmail API credentials

1. Go to [Google Cloud Console](https://console.cloud.google.com/)
2. Create a project → enable the **Gmail API**
3. Create **OAuth 2.0 credentials** → Desktop app
4. Add your Gmail address as a **Test user** (APIs & Services → OAuth consent
   screen → Test users)
5. Download credentials → save as `credentials.json` in this directory

### 3. First run

All scripts are run from the project root with `PYTHONPATH=src`:

```bash
PYTHONPATH=src python -m download_emails --max-results 50   # smoke test
PYTHONPATH=src python -m validate_emails
PYTHONPATH=src python -m parse_recruiters --dry-run
```

If that looks good, do the full download:

```bash
PYTHONPATH=src python -m download_emails
```

---

## Workflow

### Initial download

```bash
# Download all matching emails (can take several minutes for large inboxes)
PYTHONPATH=src python -m download_emails

# Optionally limit to a date range:
PYTHONPATH=src python -m download_emails --after 2023-01-01 --before 2025-01-01

# Limit for testing:
PYTHONPATH=src python -m download_emails --max-results 100
```

### Validate the cache

```bash
PYTHONPATH=src python -m validate_emails
PYTHONPATH=src python -m validate_emails --verbose   # show per-email warnings
```

Exit code 0 = OK, 1 = critical issues found, 2 = file not found.

### Parse recruiters

```bash
# Writes out/recruiters.json
PYTHONPATH=src python -m parse_recruiters

# Filter by date without re-downloading:
PYTHONPATH=src python -m parse_recruiters --filter-after 2024-01-01

# Test changes without writing files (prints JSON to stdout):
PYTHONPATH=src python -m parse_recruiters --dry-run

# Verbose scoring output:
PYTHONPATH=src python -m parse_recruiters --verbose

# Save to a specific directory:
PYTHONPATH=src python -m parse_recruiters --output-dir ./output
```

### Incremental update

```bash
# Fetch emails newer than the last download and append to out/emails.json
PYTHONPATH=src python -m update_emails

# Auto-run full download if out/emails.json doesn't exist yet:
PYTHONPATH=src python -m update_emails --auto-init
```

### Iterate on keyword tuning

Edit `config.toml`, then re-run parse — no API calls needed:

```bash
PYTHONPATH=src python -m parse_recruiters --dry-run --verbose
```

---

## CLI reference

### `download_emails`

| Flag | Default | Description |
|---|---|---|
| `--after YYYY-MM-DD` | — | Only emails on/after this date |
| `--before YYYY-MM-DD` | — | Only emails on/before this date |
| `--max-results N` | all | Stop after N emails |
| `--output-dir DIR` | `out` | Where to write `emails.json` |
| `--credentials PATH` | `credentials.json` | OAuth credentials file |
| `--token PATH` | `token.json` | OAuth token cache |
| `--verbose` | off | DEBUG log output |
| `--quiet` | off | Warnings and errors only |

### `validate_emails`

| Flag | Default | Description |
|---|---|---|
| `--input PATH` | `out/emails.json` | Cache file to validate |
| `--verbose` | off | Show per-email warnings |
| `--quiet` | off | Only print final result line |

### `parse_recruiters`

| Flag | Default | Description |
|---|---|---|
| `--input PATH` | `out/emails.json` | Cache file to read |
| `--output-dir DIR` | `out` | Where to write `recruiters.json` |
| `--filter-after YYYY-MM-DD` | — | Ignore emails before this date |
| `--filter-before YYYY-MM-DD` | — | Ignore emails after this date |
| `--config PATH` | `config.toml` | Configuration file |
| `--dry-run` | off | Print JSON to stdout, don't write files |
| `--verbose` | off | Show per-email scoring details |
| `--quiet` | off | Only print final summary line |

### `update_emails`

| Flag | Default | Description |
|---|---|---|
| `--input PATH` | `out/emails.json` | Existing cache file |
| `--output-dir DIR` | same as input | Where to write updated cache |
| `--credentials PATH` | `credentials.json` | OAuth credentials file |
| `--token PATH` | `token.json` | OAuth token cache |
| `--auto-init` | off | Run full download if cache missing |
| `--verbose` | off | DEBUG log output |
| `--quiet` | off | Warnings and errors only |

---

## Running tests

```bash
pytest              # run all tests
pytest -v           # verbose output
pytest src/email_utils/   # run tests for one module
```

---

## Configuration (`config.toml`)

Edit `config.toml` to tune the parser without touching Python code.
TOML format is used specifically so you can add comments explaining *why*
each pattern exists.

Key sections:

- `[scoring]` — `min_score`, confidence tier thresholds
- `[keywords]` — `strong_positive`, `moderate_positive`, `negative` pattern lists
- `[keywords.remote]` / `[keywords.onsite]` — track classification patterns
- `[exclusions]` — `blocked_sender_patterns`, `blocked_domains`,
  `blocked_subject_patterns`, `allowed_sender_patterns`
- `[domains]` — known recruiter agency domains (bonus score)
- `[download]` — Gmail search query, batch sizes, default output dir

---

## Output

### `recruiters.json` fields

| Field | Description |
|---|---|
| `email_id` | Gmail message ID |
| `thread_id` | Gmail thread ID |
| `name` | Recruiter display name |
| `email` | Email address |
| `company` | Company/agency (from domain or body) |
| `phone` | Phone number if found in email |
| `linkedin` | LinkedIn profile URL if found |
| `last_contact` | Date of most recent email (YYYY-MM-DD) |
| `subject` | Subject of the triggering email |
| `body_preview` | First 50 words of the email body |
| `track` | Remote-Only / Onsite/Hybrid / Unknown |
| `confidence` | high / medium / low (based on score) |
| `score` | Raw numeric score |
| `matched_keywords` | Up to 10 scoring reasons |
| `status` | Defaults to "To Contact" |

### `emails.json` structure

```json
{
  "metadata": {
    "schema_version": 1,
    "downloaded_at": "2025-01-15T10:30:00+00:00",
    "total_count": 1842,
    "date_min": "2022-03-01",
    "date_max": "2025-01-14",
    "query": "\"recruiter\" OR ..."
  },
  "emails": [
    {
      "id": "18abc123...",
      "thread_id": "18abc123...",
      "from_raw": "Jane Doe <jane@recruitco.com>",
      "from_email": "jane@recruitco.com",
      "from_name": "Jane Doe",
      "subject": "Senior Engineer opportunity at Acme",
      "date_raw": "Mon, 14 Jan 2025 09:15:00 -0500",
      "date": "2025-01-14",
      "body": "Hi, I came across your profile..."
    }
  ]
}
```

---

## Loading into PostgreSQL

After running `parse_recruiters`, load `out/recruiters.json` into your
database. Example using psycopg2:

```python
import json, psycopg2

with open('out/recruiters.json') as f:
    recruiters = json.load(f)

conn = psycopg2.connect("dbname=yourdb")
cur = conn.cursor()
for r in recruiters:
    cur.execute("""
        INSERT INTO recruiters
            (email, name, company, phone, linkedin, last_contact,
             subject, body_preview, track, confidence, score, status)
        VALUES
            (%(email)s, %(name)s, %(company)s, %(phone)s, %(linkedin)s,
             %(last_contact)s, %(subject)s, %(body_preview)s, %(track)s,
             %(confidence)s, %(score)s, %(status)s)
        ON CONFLICT (email) DO UPDATE SET
            last_contact = EXCLUDED.last_contact,
            score = EXCLUDED.score
    """, r)
conn.commit()
```

---

## Troubleshooting

**`credentials.json not found`**
Download OAuth credentials from Google Cloud Console → save as `credentials.json`.

**`Access blocked: app has not completed verification`**
Go to APIs & Services → OAuth consent screen → Test users → add your Gmail address.

**`No recruiters found`**
- Lower `min_score` in `config.toml` (try `1`)
- Add patterns to `strong_positive` or `moderate_positive`
- Remove domains from `blocked_domains` if legitimate recruiters are being blocked
- Run `python -m parse_recruiters --verbose` to see why emails are filtered out

**Browser authorization doesn't work**
Delete `token.json` and try again to force re-authorization.

---

## Security

- `credentials.json` and `token.json` contain OAuth secrets — never commit them
- `out/emails.json` contains your email content — keep it private
- The entire `out/` directory is in `.gitignore`
- The script only requests `gmail.readonly` scope — it never modifies or deletes mail

---

## Design notes

- **Cache is append-only**: `update_emails.py` never removes emails, even if
  they were deleted on Gmail's servers. This is intentional — you want a
  stable local dataset for analysis.
- **1-day overlap buffer**: Gmail's `after:` filter operates on calendar days,
  not timestamps. `update_emails.py` fetches from 1 day before the last
  download to avoid missing boundary emails. Duplicates are silently discarded.
- **Atomic writes**: All file writes go through a temp-file-then-rename cycle
  so a crash mid-write never corrupts the cache.
- **Token refresh per batch**: OAuth tokens expire after ~1 hour. Long downloads
  refresh the token before each fetch batch.
