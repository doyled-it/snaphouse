# Claude usage feed endpoint (H3b) plan

Goal: the hub half of the Mac Claude usage feed. One authenticated `POST /api/boards/feed`
on the boards service fills `blocks.claude` in `board-data.json`. The Mac job is a later PR.

Design points settled in the brief and the frame boards design:

- Body is exactly `{"claude": {"limits": [...]}}` or `{"claude": null}`; strict types, fixed 400 sentence.
- Shared secret in `X-Snaphouse-Feed`, `hmac.compare_digest`, file `feed-secret` (0600 in the 0700
  boards directory). No file means 404. 5 wrong secrets in a minute means 429 for the rest of it.
- Home origin only (same rule as every boards route). Body cap 4 KB, `Content-Length` required, read with a deadline.
- Block `{as_of: receive time, stale_after_s: 600, data}`; last document persisted in `claude.json` (0600).
  Republished only when shown values change (whole percent, reset to the minute); `as_of` of an identical post
  moves on at most once a minute (the printer rule), so a steady feed does not rewrite the file.
- `GET /api/boards/feed/status` gives `{configured, last_post_age_s}` for the settings page.
- CLI `snaphouse feed setup | rotate | status`; setup and rotate print the secret once, and only to a TTY.

Tasks (each TDD, tests first):

1. `lib/snaphouse/claudefeed.py`: body validation, display values, secret read, rate limiter, store.
2. Service and HTTP: feed route, status route, origin, body reading, `Context.claude`, `claude_block`.
3. CLI `lib/snaphouse/feed.py` and `bin/snaphouse` wiring.
4. nginx exact-match location with a 4k body cap, role digest list, docs (AGENTS.md, cross-repo-features.md).
