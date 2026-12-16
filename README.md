## Blogroll

`blogroll/index.md` and `blogroll/index.html` are kept in sync by the
`Sync blogroll` GitHub Action on every push to `main`:

- Add or remove a URL in `index.md` (one per line, optionally
  `[Custom title](URL)`): the action fetches the title and favicon,
  updates `index.html`, and pushes. Custom titles also update existing entries.
- Edit only `index.html`: the action rewrites `index.md` to match.
- `blogroll/publication-dates.json` records each post's original publication
  date, the source used to verify it, and a short evidence note. Changes to
  this file also trigger the sync.

The page, Markdown list, and RSS feed all use newest-first publication order.
There is no shuffle or featured priority. Dates are shown beside the posts.
Month-only dates follow fully dated posts in the same month; posts without a
confirmed publication date go last. Equal dates keep their existing order.

For new URLs, the script checks explicit publication metadata, including
`article:published_time` and article JSON-LD `datePublished`. It never uses
modification dates, HTTP `Last-Modified`, or the date a URL was added here.
If metadata is missing, check the author's article, index, or feed and fill in
`published` in `publication-dates.json` as `YYYY-MM-DD` or `YYYY-MM`, preserving
the precision the author provides. Keep `published: null` when unconfirmed.
For an owner-supplied approximate date, set `approximate: true`; the page labels
it with “Around”. Existing date records are preserved across syncs.

Run it locally with `python3 scripts/sync_blogroll.py --from md` (or `--from html`).
The script also updates `blogroll/feed.xml`, an RSS feed of the blogroll links.
RSS keeps each original URL as its GUID and includes `pubDate` for exact dates.
Month-only and unknown dates omit `pubDate` because RSS requires a day.

Run the sync tests with `python3 -m unittest discover -s scripts -p 'test_*.py'`.
