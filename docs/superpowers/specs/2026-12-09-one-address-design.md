# One address for the house page (design)

Date: 2026-12-09. Owner approved the direction in the level 1 session ("Yes, plan it").

## Why

The owner keeps Proton VPN on at all times, which takes the phone's only VPN slot (so Tailscale is
out). With Proton on, the phone reaches the hub through the Cloudflare tunnel even at home, and the
hub treats every tunnel request as untrusted: music control, board edits, calendars, live preview
and other writes are refused, and some links point at `house.local`. The owner finds the
home/away split annoying and asked for native apps; native apps would hit the same refusals, so
the fix is on the hub.

## Goal

`https://house.doyled-it.com` behaves the same at home and away for people signed in through
Cloudflare Access. `http://house.local` on the LAN keeps working as today.

## Non-goals

- No native iOS or Android app.
- No change to Cloudflare Access policies from code (the owner manages them in the dashboard).
- No emails or other personal data in the public repos.

## Anti-goals

- A forged header from anywhere (LAN included) must never be treated as signed in.
- Opening the garage door must not get easier than today.

## Design

1. **Verified origin.** Add a third value of `X-Snaphouse-Origin`: `member`. nginx keeps computing
   `home` exactly as today. For a request with Cloudflare headers, nginx asks a small new hub
   service (`auth_request`) to verify `Cf-Access-Jwt-Assertion`: RS256 signature against the team's
   keys at `https://curly-poetry-9741.cloudflareaccess.com/cdn-cgi/access/certs` (cached, refetched
   on an unknown `kid`, fail closed when unreachable and nothing cached), `aud` equal to the Access
   app's AUD tag, `iss` equal to the team domain, `exp`/`nbf` valid with small skew. Verified means
   `member`; anything else stays `tunnel`. Team domain and AUD go in `vars/all.yml` (both are public:
   they appear in the login redirect). AUD:
   `bfb2a74dd6653ba43f0d75b82507ce70ad8759e7e9622653d997cdfeb90dc914`.
2. **Allow list lives in Cloudflare.** Access only issues tokens to people its policy allows, so the
   hub checks the token, not emails. No emails in the repo.
3. **Services treat `member` like `home`** in every consumer of the origin header: snaphouse
   `artadmin`, `boardpreview`, `musicservice`, `boards`, the nginx confs that set or forward the
   header, and homebody `api.py`. Exceptions:
   - Garage door command: from `member` it keeps today's remote rules (remote control must already
     be on; enabling remote control remotely stays refused). `member` replaces today's unverified
     `Cf-Access-Authenticated-User-Email` check, so it gets stricter, not looser.
   - "Count this phone as home" stays `home` only (it needs the phone's LAN address to find its
     Wi-Fi MAC). The page says so in one plain sentence when it is refused.
4. **Page.** Links and hints that send people to `house.local` point to `https://house.doyled-it.com`
   instead (the remote hint added in snaphouse #174 included). "Only works on the home Wi-Fi" copy
   shows only when the hub really refuses (a `tunnel` request).
5. **Port.** The verifier takes the next free hub port, 8788 (check `vars/all.yml` first).

## Owner tasks (level 1 asks; not code)

- Confirm the Access policy allows only the two household emails, and both email accounts have 2FA.
- Pick an Access session length (suggest 1 month).

## Left to the builder

Verifier language and library (Python, matching the other hub services; a maintained JWT library
via uv is fine), cache timing, test layout, nginx details. Cross-repo: snaphouse and homebody each
get their own branch and PR, and `docs/cross-repo-features.md` documents the new origin value.
