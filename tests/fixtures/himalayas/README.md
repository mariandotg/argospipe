Recorded 2026-12-09 from the public Himalayas search API (no key):

    https://himalayas.app/jobs/api/search?country=AR&sort=recent&q=<query>&page=<n>

- `java_p1.json`, `java_p2.json`: q=java, pages 1 and 2. `node_p1.json`: q=node, page 1.
- Jobs trimmed to 3 per page; the first node job is the first java job (cross-query duplicate).
- `description` cut to 1500 characters at a tag boundary.
- `locationRestrictions` cut to 6 countries (always including Argentina) and `timezoneRestrictions` to 3.
- `limit` and `totalCount` hand-edited to match the trimmed pages; `comments` replaced with `x`.
- Two jobs keep an empty `locationRestrictions` (worldwide).
