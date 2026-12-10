# argospipe

Local CLI that pulls job offers from your sources, drops the ones that clearly do not fit, ranks the rest, and uses an LLM to score each remaining offer against your profile—with reasons grounded in your CV. Everything runs on your machine with your own LLM API key; nothing is sent to a hosted argospipe service.

Full spec: [`docs/spec.md`](docs/spec.md).

## Install

Requires Python 3.12+ and an [OpenAI API key](https://platform.openai.com/) (default) or an [Anthropic API key](https://console.anthropic.com/) if you choose Anthropic during setup.

```bash
uv tool install git+https://github.com/mariandotg/argospipe
```

Set `OPENAI_API_KEY` or store the key in the OS keyring during `argospipe init` (`argospipe` / `openai`). For Anthropic, set `provider: anthropic` in `config.yaml` and use `ANTHROPIC_API_KEY` or keyring user `anthropic`.

## Quick start

```bash
argospipe init    # CV, profile, preferences, API key, and sources
argospipe run     # fetch, filter, match new offers, open the HTML report
```

## Commands

- **`init`** — Interactive setup: CV, profile, preferences, API key, and sources. Flag: `--force` (overwrite existing files).
- **`run`** — Read your sources, match new offers, and open the report. Flags: `--dry-run` (skip the LLM), `--json` (print JSON; the report file is still written), `--max-matches <int>` (cap LLM matches), `--no-open` (do not open the report), `--all` (also show applied and discarded offers), `--notion-writeback`.
- **`report`** — Open the inbox: every open offer that still meets your threshold and `max_age_days`, from all past runs. It reads only the local database (no sources, no LLM). Flags: `--all`, `--no-open`. The report of `run` shows the same inbox and marks the matches of that run as `nuevo`.
- **`mark <job-id> <applied|interview|discarded>`** — Record what you did with an offer. Use the id shown in the report (a prefix is enough). Flag: `--note <str>`.
- **`stats`** — Show run count, matching cost, kit cost, and applied and interview counts.
- **`profile import <cv>`** — Extract your profile from a CV (PDF or text) into `profile.yaml`. Flags: `--force`, `--model <str>` (model; provider from config).
- **`sources add <url>`** — Add a Greenhouse, Lever, Ashby, BambooHR, or Recruitee job board from its careers URL. Flag: `--name <str>` (company name).
- **`sources list`** — List configured sources.
- **`eval --model <str>`** — Compare models against your own scores: agreement and cost. Repeat `--model` to compare several. Flags: `--pairs <path>` (default `eval/pairs.yaml`; start from `eval/pairs.example.yaml`), `--threshold <int>`, `--json`. Use **`eval sample`** to build `eval/pairs.yaml` from your local database (`--n`, `--out`, `--force`, `--seed`).
- **`schedule`** — Run argospipe every day (launchd on macOS, cron on Linux). Flags: `--at <HH:MM>` (default `09:00`), `--remove`.

## Sources

| Source | Modality | Language | Notes |
|--------|----------|----------|-------|
| **Greenhouse, Lever, Ashby, BambooHR, Recruitee** | Per posting (remote, hybrid, onsite) | As written by the company | Public career-page APIs of one company each. Add with `argospipe sources add <careers-url>` (e.g. `boards.greenhouse.io`, `jobs.lever.co`, `jobs.ashbyhq.com`, `<slug>.bamboohr.com`, `<slug>.recruitee.com`). |
| **Get on Board** (`getonboard`) | Fully remote, remote local (residents only), hybrid, onsite | Spanish and English | Public API. Config: `categories`, `remote_modalities` (default `fully_remote`). Reads the published salary range and the applications count. |
| **EPAM Anywhere** (`epam`) | Remote | English | Public careers API. Config: `country` (default `Argentina`). |
| **Himalayas** (`himalayas`) | Remote | English | Public search API. Config: `country` (default `AR`), `queries`, `max_pages` (default 5, 20 offers per page, newest first). Credit: [Himalayas](https://himalayas.app/). The report links each offer back to Himalayas. |
| **Jobicy** (`jobicy`) | Remote | English | Public jobs API. Config: `geo` (default `argentina,latam`), `industry`, `level`. Credit: [Jobicy](https://jobicy.com/). The report links each offer back to Jobicy. |
| **CSV / JSON** | Whatever your file says | Any | Add a `file` source in `config.yaml` (example below). Each row/object is a job record. **Required columns/keys:** `title`, `company`, `url`. **Optional:** `location`, `description`, `posted_at`, `source_name`, `source` (defaults to `file`), `external_id` (defaults to `url`). |
| **Notion** | Whatever your database says | Any | A Notion database where your bot (or you) stores offers. Property mapping and setup: [`docs/notion-schema.md`](docs/notion-schema.md). Token via `argospipe sources add-notion` or `init` (keyring); `NOTION_TOKEN` still works and takes precedence. |

Source terms:

- **Jobicy** allows one automated pass per hour. argospipe stores the start time of the last pass in `jobicy_last_pass` in the data directory and skips the fetch inside that hour. It waits on HTTP 429.
- **Himalayas** and **Jobicy** require credit with a link to the source. The report shows both.
- **BambooHR** and **Recruitee**: the terms of service contain no ban on reading public career pages (review of 2026-12-09 in [`tests/fixtures/ats/README.md`](tests/fixtures/ats/README.md)). argospipe makes one list request per board.

`getonboard`, `epam`, `himalayas` and `jobicy` have no `sources add` command. Add them to `config.yaml` by hand (see the example below). `sources list` shows them.

A `file` source in `config.yaml`:

```yaml
# config.yaml
sources:
  - type: file
    path: /Users/you/jobs/offers.csv  # absolute; ~ is not expanded
```

### Example: remote from LATAM

`config.yaml`:

```yaml
# config.yaml
sources:
  - type: getonboard
    categories: [programming]
    remote_modalities: [fully_remote]
  - type: epam
    country: Argentina
  - type: himalayas
    country: AR
    queries: [backend, java, node]
```

`profile.yaml` (`max_age_days: 7` drops offers posted more than 7 days ago; `residence_country` tells the matcher where you live, so it can judge remote eligibility):

```yaml
# profile.yaml
profile:
  roles: [backend engineer]
  seniority: senior
  years_experience: 8
  stack: [java, spring, node, typescript]
  languages: [Spanish, English]
preferences:
  modalities: [remote]
  residence_country: Argentina
  max_age_days: 7
  preferred_languages: [es, en]
```

## What we do not scrape

argospipe reads public APIs and JSON endpoints only. It does not parse HTML pages.

- **LinkedIn**: never. Its terms forbid it.
- **Any site whose terms forbid automated access**: never. We read the terms before we add a source.
- **HTML scraping in general**: not used. If a site has no public API or JSON feed, it is not a source.
- **Rate limits**: sources run at low rate (one list request per board, pauses between pages). The Jobicy hourly limit is enforced in code.

## Privacy

- Runs locally. SQLite DB, config, and reports live under the app data directory from [`platformdirs`](https://github.com/tox-dev/platformdirs) (override with `ARGOSPIPE_HOME`).
- Your CV file is not stored—only the extracted profile in `profile.yaml`.
- API keys are read from `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` or the OS keyring (`argospipe` / `openai` or `anthropic`); they are never logged or written to config.
- Matching calls send only your profile, preferences, and the job text to the configured LLM provider—not your full CV on each run.

## Cost per run

Defaults (in `config.yaml` if you do not override):

| Setting | Default |
|---------|---------|
| Provider | `openai` |
| Model | `gpt-6-luna` |
| Max LLM matches per run | `15` |
| Per-run cost cap | `$1.00` |

Price per million tokens comes from the `pricing` table in `config.yaml` (editable). Cost per match:

| Provider | Model | Input / output (USD per M tokens) | Tokens per match | Cost per match |
|----------|-------|-----------------------------------|------------------|----------------|
| OpenAI | `gpt-6-luna` | $0.10 / $0.50 | not measured | not measured |
| Anthropic | `claude-haiku-4-5` | $1 / $5 | not measured | **$0.007** (measured) |

With Haiku 4.5, 15 matches cost about **$0.11**. The early estimate in [`docs/spec.md`](docs/spec.md) (~3,000 input and ~300 output tokens, $0.0045) is lower than the measured value.

Application kits (for matches at or above `kit_threshold`, default 80) cost extra and are not measured yet. `argospipe stats` shows the matching cost and the kit cost separately.

Offers already matched in an earlier run are skipped and cost nothing. The run stops matching when accumulated cost reaches `max_cost_per_run_usd` (default $1), so the cap is a safety rail rather than the usual limit at default settings.

## License

MIT — see [`LICENSE`](LICENSE).

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md).
