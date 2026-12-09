# ATS fixtures

Captured 2026-10-01 with `curl -m 60 -A "argospipe-fixtures/0.1"`. Public job-board APIs only.
Unit tests read these files and never call the network.

## URLs

| ATS | Fixture | URL |
|---|---|---|
| Greenhouse | `greenhouse/datadog.json` | `https://boards-api.greenhouse.io/v1/boards/datadog/jobs?content=true` |
| Greenhouse | `greenhouse/gitlab.json` | `https://boards-api.greenhouse.io/v1/boards/gitlab/jobs?content=true` |
| Lever | `lever/dlocal.json` | `https://api.lever.co/v0/postings/dlocal?mode=json` |
| Lever | `lever/yuno.json` | `https://api.lever.co/v0/postings/yuno?mode=json` |
| Ashby | `ashby/nubank.json` | `https://api.ashbyhq.com/posting-api/job-board/nubank` |
| Ashby | `ashby/supabase.json` | `https://api.ashbyhq.com/posting-api/job-board/supabase` |
| Greenhouse | `greenhouse/empty.json` | `.../boards/test/jobs?content=true` (200) |
| Lever | `lever/empty.json` | `.../postings/demo?mode=json` (200) |
| Ashby | `ashby/empty.json` | `.../job-board/deel` (200) |
| all | `<ats>/not_found.json` | slug `argospipe-nope-xyz` (404) |

Empty slugs are found by probing, not by design. They can start to hold postings. The fixtures keep the captured bodies.

## How trimmed

- Keep the first 3 postings of the list. Keep every field of each posting, unchanged.
- Pretty-printed with 2 spaces (`json.dumps(indent=2, ensure_ascii=False)`).
- Greenhouse `meta.total` keeps the **real** total (442 / 205), so it does not match the 3 jobs kept.
- `empty.json` and `not_found.json` are the raw bytes (compact, no trailing newline).
- Raw sizes before trim: Greenhouse 3–5 MB, Ashby 0.6–1.7 MB, Lever 0.6–0.8 MB.

## Differences vs the spec table

- **Greenhouse.** `.jobs[]` and `meta.total`. No pagination: one response holds all jobs. `?content=true` is required for the description. Without it, `content`, `departments` and `offices` are absent.
  - `content` is HTML-escaped (`&lt;div&gt;`). The adapter must `html.unescape` it, then strip tags.
  - Fields: `id` (int), `title`, `absolute_url`, `location.name` (free text), `updated_at`, `first_published`, `company_name`, `requisition_id`.
  - `absolute_url` can point to the company's own site (Datadog) instead of `job-boards.greenhouse.io`.
- **Lever.** Top-level **array**, not an object. `?mode=json` is accepted but is the default: the URL without it returns the same JSON. `limit` works. We did not use `skip`.
  - Fields: `id` (uuid), `text` (title), `hostedUrl`, `applyUrl`, `createdAt` (epoch ms, int), `categories.location`, `categories.allLocations[]`, `country` (ISO-2), `workplaceType`.
  - `workplaceType` values seen: `remote`, `hybrid`, `onsite` (no hyphen).
  - Description: `descriptionPlain` / `description` (HTML), plus `lists[]` (`{text, content}` sections), `additional*` and `opening*`.
  - **A posting can have all description fields blank** (Yuno, third posting). `descriptionBody*` can also be blank while `descriptionPlain` is filled.
- **Ashby.** `.jobs[]` and `apiVersion: "1"`. No pagination, no query params needed.
  - Fields: `id` (uuid), `title`, `jobUrl`, `applyUrl`, `location` (free text), `secondaryLocations[]` (`{location, address}`), `publishedAt` (ISO), `descriptionHtml`, `descriptionPlain`, `isListed`.
  - **`isRemote` and `workplaceType` can be `null`** (3 of 115 for Nubank, 19 of 48 for Supabase). Values seen: `Remote`, `Hybrid`, `OnSite`.
  - `address.postalAddress` can be `{}`. Country is `addressCountry` as a full name (`United States`), not ISO.
  - The empty-board response has no `meta`, only `apiVersion`.

## Empty and 404 behavior

| ATS | Empty board (200) | Unknown slug (404) |
|---|---|---|
| Greenhouse | `{"jobs":[],"meta":{"total":0}}` | `{"status":404,"error":"Job not found"}` |
| Lever | `[]` | `{"ok":false,"error":"Document not found"}` |
| Ashby | `{"jobs":[],"apiVersion":"1"}` | `Not Found` (plain text, **not JSON**) |

Greenhouse and Ashby also return 404 for some slugs that exist elsewhere (`demo` on Greenhouse and Ashby). Lever returns 200 `[]` for `demo`. An adapter must treat 404 as "bad slug", and 200 with an empty list as "no jobs".

## BambooHR and Recruitee (captured 2026-12-09)

Captured with `curl -m 30 -A "argospipe-fixtures/0.1"`. Public career endpoints only. `robots.txt` of both sites allows these paths.

| ATS | Fixture | URL |
|---|---|---|
| BambooHR | `bamboohr/parser.json` | `https://parser.bamboohr.com/careers/list` |
| BambooHR | `bamboohr/parser_171_detail.json`, `parser_469_detail.json` | `https://parser.bamboohr.com/careers/{id}/detail` |
| BambooHR | `bamboohr/bitso.json` | `https://bitso.bamboohr.com/careers/list` |
| BambooHR | `bamboohr/bitso_1005_detail.json` | `https://bitso.bamboohr.com/careers/1005/detail` |
| BambooHR | `bamboohr/empty.json` | `https://muttdata.bamboohr.com/careers/list` (200, no jobs; raw bytes) |
| Recruitee | `recruitee/somniosoftware.json` | `https://somniosoftware.recruitee.com/api/offers/` |
| Recruitee | `recruitee/not_found.json` | slug `nope-argospipe-xyz` (404; raw bytes) |

How trimmed:

- `bamboohr/parser.json` keeps 4 of 33 listed jobs (ids 86, 133, 171, 469): two hybrid and two remote. `meta.totalCount` keeps the real value.
- `recruitee/somniosoftware.json` keeps 3 of 10 offers (two remote, one on-site), every field unchanged.
- Other files are complete. All are pretty-printed with 2 spaces, except the raw ones.

Behavior:

- **BambooHR.** `/careers/list` returns `result[]` in one response, with no pagination. `locationType`: `"1"` remote, `"2"` hybrid, `"0"` on-site. Remote jobs have empty `location` and use `atsLocation.country`, or have no location at all (Bitso). The description exists only in `/careers/{id}/detail` (`result.jobOpening.description`, HTML, plus `datePosted`). Unknown slugs often return 302 to `www.bamboohr.com`, or 200 with an empty list.
- **Recruitee.** `/api/offers/` returns `offers[]` in one response, with no pagination. `remote`, `hybrid`, `on_site` are booleans. `location` is `Remote job` for remote offers. Real countries are in `locations[]`. Unknown slug: 404 `{"error":"Not Found"}`.

### Terms review (2026-12-09)

| ATS | Terms page read | Conclusion |
|---|---|---|
| BambooHR | `https://www.bamboohr.com/legal/terms-of-service` (last updated 2026-09-18) | Section 4.2 bans robots and spiders that copy content from the Service. It binds customers and their users, not visitors of public career pages. No clause covers public listings. No prohibition found. |
| Recruitee (Tellent) | `https://recruitee.com/terms` (last modified 2026-06-15; `/legal/terms-of-use` returns 404) | No clause on scraping or automated access. Section 2.9 says the Careers Site is meant to give the public a list of job openings and is not private. No prohibition found. |

Both reviews read the public pages through a summarizer, not by hand. Revisit them if either page changes. The adapters stay low-rate: one list request per board, and BambooHR detail requests only for remote jobs, one at a time with a pause.
