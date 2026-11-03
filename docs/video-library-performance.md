# Video library pagination

The Videos page fetches 12 videos by default, with 24 and 48 available in the
page-size control. Search matches names (case insensitive) and full or partial
video UUIDs, with or without hyphens. Sorting supports upload date, name and
duration in either direction. Unknown durations sort last; UUID breaks ties.

Selection applies only to the current page and clears when changing page,
search or sort. Refresh preserves selections still visible. Upload, rename,
delete and plugin submission refresh the current page; deleting the last video
on a page moves to the last available page.

## Requests and database work

`GET /api/video/list` accepts `page` (default 1), `page_size` (default 12,
maximum 48), `search` (maximum 256 characters), and `sort` (`date`, `-date`,
`name`, `-name`, `duration`, `-duration`; default `-date`). Invalid parameters
return HTTP 400. Out-of-range pages clamp to the last available page.

The response contains `entries`, `page`, `page_size`, `pages`, filtered `total`
and unfiltered `total_videos`. Each entry includes timeline count and a
`progress` object with `total`, `completed` and `active` analysis counts.
External callers that previously assumed this endpoint returned the entire
library must now iterate pages.

The query slices videos before aggregating their timelines and plugin runs.
A nonempty page uses four database queries (five with search), independent of
page size. Migration `0033_video_library_index` adds the owner/date/UUID index
for the default order. Apply migrations when deploying the backend and rebuild
the frontend together with this API change.

The page does not fetch global timeline or analysis lists. It polls every five
seconds only while visible videos have active analyses, and stops when hidden
or navigating away. Returning to the tab or using Refresh updates external
changes. Search is debounced by 350 ms; stale responses cannot overwrite newer
results or repopulate the video list after logout.

Opening the plugin dialog lazily fetches catalogs and timeline metadata for
the selected videos through `timeline/list_all?video_ids=...`. This accepts
1–48 IDs and omits segment references. The existing unscoped timeline endpoint
retains its behavior for compatibility.

## Verification

- Backend regression tests: `backend.test_video_list`, covering pagination,
  search, ordering, ownership, validation, page-scoped aggregation and query
  budgets. Run through Django's test runner with PostgreSQL configured.
- Frontend: `cd frontend` then `node --test tests/video-list-store.test.cjs`.
- Production bundle: `npm run build` in `frontend` (the existing webpack setup
  requires `NODE_OPTIONS=--openssl-legacy-provider` on recent Node versions).
- Browser smoke test: search, sorting, next page, selection clearing, empty
  results and lazy scoped plugin requests against an isolated preview database.

A local PostgreSQL synthetic test with 3,500 videos, 140,000 timelines and
45,500 completed plugin runs measured the old unpaginated video response at
1,049,969 bytes / 82.73 ms median versus 4,392 bytes / 4.36 ms for the first
12-video page (five warm runs each). These are local endpoint measurements,
not production page-load guarantees; the old global timeline requests are
excluded from the comparison.
