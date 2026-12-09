Recorded 2026-12-09 from the public Jobicy jobs API (no key):

    https://jobicy.com/api/jobs?geo=argentina,latam&industry=engineering&level=senior&count=5[&cursor=<nextCursor>]

- `page1.json`: first page (count=5). `page2.json`: second page, same filters.
- `page2.json`: `hasMore` is false and `nextCursor` null by hand, to mark the last page.
- `page1.json` `nextCursor` replaced with `cursor-page-2`. The real cursor expires after 24 hours.
- `jobDescription` cut to 1500 characters at a tag boundary; `jobExcerpt` rebuilt from it.
- `jobGeo` of the translation offers cut to 5 countries.
- `page2.json` holds two "English to X Review Lead" offers that Jobicy mislabels as senior engineering.

Jobicy terms (https://jobicy.com/jobs-rss-feed, Fair use; jobi.cy/apidocs redirects there):

- Start a new automated pass no more than once per hour and follow its cursor pages sequentially.
  The source stores the start time of the last pass in `<data dir>/jobicy_last_pass` and skips the fetch inside the hour.
- Credit Jobicy as the source with a clickable link to the offer page; apply links stay on jobicy.com.
- At most 30 requests per second per IP. On HTTP 429, wait for `Retry-After`.
