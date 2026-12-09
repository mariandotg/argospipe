Recorded 2026-12-09 from the public careers-page.com (Manatal) JSON API, no key, no HTML:

    https://www.careers-page.com/api/v1.0/c/darwoft/jobs/
    https://www.careers-page.com/api/v1.0/c/inclusioncloud/jobs/[?page=2]

- `darwoft.json`: the whole board (9 offers, one page, `next` null).
- `inclusioncloud_page1.json`: 3 of the 10 offers of page 1. `next` points to `?page=2`.
- `inclusioncloud_page2.json`: 2 of the 10 offers of page 2. `next` set to null by hand, to mark the last page.
- `description` cut to about 1200 characters at a `</p>` boundary.
- Response shape: `{count, next, previous, results[]}`, 10 offers per page, `next` is the absolute URL of the next page.
- Offer fields: `id`, `hash`, `position_name`, `description` (HTML), `country`, `state`, `city`, `address`, `zipcode`, `location_display`.
  There is no modality field and no posting date.
- The Inclusion Cloud slug is `inclusioncloud` (`inclusion-cloud` returns 404). A page past the last one returns 404 `{"detail":"Invalid page."}`.
