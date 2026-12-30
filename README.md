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
- **`report`** — Open the inbox: every open offer that still meets your threshold and `max_age_days`, from all past runs. It reads only the local database (no sources, no LLM). Flags: `--all`, `--no-open`, `--json`. The report of `run` shows the same inbox and marks the matches of that run as `nuevo`.
- **`inbox`** — List the same inbox as a table. Use `--all` to include applied and discarded offers, `--limit <int>` to cap the results, and `--json` for structured output.
- **`job <id>`** — Show a stored offer and its full description, including offers outside the inbox. Accepts a unique ID prefix and `--json`.
- **`mark <job-id> <applied|interview|discarded>`** — Record what you did with an offer. Use the id shown in the report (a prefix is enough). Flags: `--note <str>`, `--json`.
- **`stats`** — Show run count, matching cost, kit cost, fill cost, applied and interview counts, and the median minutes per application. Accepts `--json`.
- **`serve`** — Run the local API for the browser extension on `127.0.0.1` only. It prints the token to pair the extension. Flags: `--port <int>` (default `8765`), `--rotate-token`.
- **`profile import <cv>`** — Extract your profile from a CV (PDF or text) into `profile.yaml`. Flags: `--force`, `--model <str>` (model; provider from config), `--json`.
- **`sources add <url>`** — Add a Greenhouse, Lever, Ashby, BambooHR, or Recruitee job board from its careers URL. Flags: `--name <str>` (company name), `--json`.
- **`sources list`** — List configured sources. Accepts `--json`.
- **`eval --model <str>`** — Compare models against your own scores: agreement and cost. Repeat `--model` to compare several. Flags: `--pairs <path>` (default `eval/pairs.yaml`; start from `eval/pairs.example.yaml`), `--threshold <int>`, `--json`. Use **`eval sample`** to build `eval/pairs.yaml` from your local database (`--n`, `--out`, `--force`, `--seed`, `--json`).
- **`schedule`** — Run argospipe every day (launchd on macOS, cron on Linux). Flags: `--at <HH:MM>` (default `09:00`; repeat it for a second daily time, e.g. `--at 09:00 --at 18:00`), `--remove`, `--json`. With two times, the JSON `at` field is `"09:00, 18:00"`.

## Mail alerts

Add a `notify` section to `config.yaml`. After each `run` (not `--dry-run`), argospipe mails the inbox offers it did not mail before: title, company, score and link. One mail has at most 10 offers; the rest go in the next run.

```yaml
# config.yaml
notify:
  host: smtp.gmail.com
  port: 587            # 465 uses TLS from the start; other ports require STARTTLS
  user: you@gmail.com  # also the sender
  to: you@gmail.com
  min_score: 80        # default: the profile threshold
```

The password never goes in `config.yaml`. Store it in the keychain with `python -m keyring set argospipe smtp`, using the Python that runs argospipe, or set `ARGOSPIPE_SMTP_PASSWORD`. A scheduled run does not inherit your shell variables, so use the keychain for `schedule`.

## JSON contract

Commands with `--json` write one JSON object to stdout. Successful responses put `ok: true`, a `warnings` array, and the command fields at the top level.

| Command | JSON fields |
| --- | --- |
| `run` | Run result fields and `report_path`. Failed sources appear in `sources` with `ok: false`. |
| `report` | `report_path` and the inbox `count`. |
| `mark` | Full job `id`, `status`, and `note`. |
| `stats` | `runs`, `matching_cost_usd`, `kit_cost_usd`, `fill_cost_usd`, `applied`, `interviews`, `discarded`, `minutes_per_application_median`, and `applications_timed`. The median is `null` when there are no timed applications. |
| `sources list` | `sources` from the config. |
| `sources add` | The added `source`. |
| `eval` | Eval result fields. |
| `eval sample` | Pair count in `pairs` and output path in `out`. |
| `schedule` | `action` (`install`, `remove`, or `instructions`), `platform`, `at`, `detail`, and `log_file`. The time is `null` on removal. The log path is available after installation. |
| `profile import` | `profile_path`, extracted candidate `profile`, and `usage` with token counts and `cost_usd`. Cost is `null` when the model has no configured price. |

`run --json` and `report --json` write the report without opening the browser. Combining `run --json` with `--notion-writeback` is a usage error.

`inbox --json` includes `threshold`, `count` after the limit, and `jobs`.

```json
{"ok":true,"warnings":[],"threshold":70,"count":0,"jobs":[]}
```

Each entry has `id`, `job`, `result`, `kit`, `cv`, and `status`. Missing results, kits, CVs, and application statuses are `null`. The CV includes `variant`, configured language keys in `langs`, the selected `path`, and whether the file `exists`. A single-file CV has an empty `langs` array. The application status includes `status`, `note`, `updated_at`, and `minutes`.

`job <id> --json` adds the entry fields at the top level, includes `job.description`, and adds `sources` with `source` and `external_id`. Its `in_inbox` field uses the default inbox filters. A null description adds a warning.

Exit code `0` means success, `1` means validation or execution failed, and `2` means a usage error. Failures include `ok: false` and an `errors` array. Each error has a `message` and, where applicable, `field` or `file`. Unknown or ambiguous IDs use `field: "job_id"`. The CLI uses this error format for usage errors when the arguments include `--json`.

## Use it from an agent

Give your agent [`skills/argospipe/SKILL.md`](skills/argospipe/SKILL.md) to run the pipeline, review offers, and propose status changes.

## Sources

| Source | Modality | Language | Notes |
|--------|----------|----------|-------|
| **Greenhouse, Lever, Ashby, BambooHR, Recruitee** | Per posting (remote, hybrid, onsite) | As written by the company | Public career-page APIs of one company each. Add with `argospipe sources add <careers-url>` (e.g. `boards.greenhouse.io`, `jobs.lever.co`, `jobs.ashbyhq.com`, `<slug>.bamboohr.com`, `<slug>.recruitee.com`). |
| **Get on Board** (`getonboard`) | Fully remote, remote local (residents only), hybrid, onsite | Spanish and English | Public API. Config: `categories`, `remote_modalities` (default `fully_remote`). Reads the published salary range and the applications count. |
| **EPAM Anywhere** (`epam`) | Remote | English | Public careers API. Config: `country` (default `Argentina`). |
| **Himalayas** (`himalayas`) | Remote | English | Public search API. Config: `country` (default `AR`), `queries`, `max_pages` (default 5, 20 offers per page, newest first). Credit: [Himalayas](https://himalayas.app/). The report links each offer back to Himalayas. |
| **Jobicy** (`jobicy`) | Remote | English | Public jobs API. Config: `geo` (default `argentina,latam`), `industry`, `level`. Credit: [Jobicy](https://jobicy.com/). The report links each offer back to Jobicy. |
| **CSV / JSON** | Whatever your file says | Any | Add a `file` source in `config.yaml` (example below). Each row/object is a job record. **Required columns/keys:** `title`, `company`, `url`. **Optional:** `location`, `description`, `posted_at`, `source_name`, `source` (defaults to `file`), `external_id` (defaults to `url`). `posted_at` accepts `YYYY-MM-DD` (with or without a time), `DD/MM/YYYY` and `DD-MM-YYYY`; the day always comes first, never `MM/DD`. An unreadable date raises a row warning and the offer is kept; the age filter then uses the date argospipe first saw it. |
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

## Assisted apply (Chrome extension)

The extension in `extension/` fills job application forms with answers from your local argospipe. It never submits a form: you review and send.

1. Build it: `cd extension && npm ci && npm run build`. In Chrome, open `chrome://extensions`, turn on developer mode, and load `extension/dist` unpacked.
2. Run `argospipe serve`. Open the extension options and paste the token.
3. Write your answers in `answers.yaml` in the data directory. It stays on your machine and is never in the repo.
4. On an application form, click the extension icon.

```yaml
# answers.yaml
facts:
  email: you@example.com
  phone: "+54 11 0000 0000"
  linkedin: https://www.linkedin.com/in/you
  salary_expectation_usd_month: "0000"
```

`answers.yaml` also accepts `eligibility_patterns`: regular expressions, matched case-insensitively against each field label. A matching field never goes to the LLM. Its card says "Respondé vos" and shows no answer. The defaults cover work authorization, visa, current or former employee of the company, relatives, demographic questions, consent and relocation, in English and Spanish. A list in the file replaces the defaults.

What the extension does:

- It reads every visible form control, also inside iframes, with its label, type and options.
- `POST /fill` sends the non-eligibility fields to one LLM call with your facts and profile. Answers are cached per offer and form.
- Native fields are filled and highlighted in yellow. Custom widgets and long texts get an inline card with a copy button.
- The CV of the kit variant is attached to the resume or CV file input, in the offer language, with no download. It does not replace a file you already chose.
- A floating box shows the offer (found by URL, or picked from the inbox), the kit, "Adjuntar CV", "Mostrar en Finder", a timer and "Lo envié". "Mostrar en Finder" selects the PDF in your file manager, so you can drag it where the attach does not work. "Lo envié" marks the offer as applied with the minutes spent.

The CV attach needs a map from CV variant to file in your profile: one path, or one path per language. The extension uses the offer language, then `en`. argospipe reads the file when the extension asks and does not copy it:

```yaml
# profile.yaml
cv_variants:
  java: [Java, Spring]
  arch: [Architecture]
cv_files:
  java:
    en: ~/Documents/CVs/cv-java-en.pdf
    es: ~/Documents/CVs/cv-java-es.pdf
  arch: ~/Documents/CVs/cv-arch-es.pdf
```

To use PDFs from sarto's role gallery, set `sarto_home` to the directory that contains `gallery/manifest.json`.
Use an absolute path or a path starting with `~/`.

```yaml
# config.yaml
sarto_home: ~/Documents/resume-workshop
```

Fills use `fill_model` (default: your matching `model`). A cheap model is enough:

```yaml
# config.yaml
fill_model: claude-haiku-4-5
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
- `argospipe serve` listens on `127.0.0.1` only. Every request needs the token in `serve_token` (data directory, mode 600). Requests from web pages are rejected; only the extension origin gets CORS headers. Any local process that can read your data directory can read the token.
- Fill calls send your facts from `answers.yaml`, your profile, the job text and the form labels to the LLM provider. Eligibility fields are never sent.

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
