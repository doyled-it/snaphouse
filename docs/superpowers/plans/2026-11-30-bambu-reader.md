# Bambu printer reader (H4)

Design: `docs/superpowers/specs/2026-11-30-frame-boards-design.md`, settled item 9 and the
security review items. This is the hub half of the printer block in `board-data.json`.

Goal: read a Bambu Lab printer on the LAN, subscribe only, and fill `blocks.printer`.

## Tasks (each is test first)

1. `lib/snaphouse/mqttmini.py`: stdlib MQTT 3.1.1 over `ssl`. Packet builders for exactly
   CONNECT, SUBSCRIBE, PINGREQ, DISCONNECT and PUBACK; no PUBLISH builder, and the encoder
   refuses type 3. Incremental parser with caps (256 KB body, 256 byte topic, 4 byte
   variable length integer), unknown packet types close the connection. Session with a
   total connect deadline, read timeouts and keepalive. Bounded jittered backoff. Tests:
   builders, parser table, fuzz, a fake TLS broker that records every byte the client sends.
2. Certificate pin (`bambu.CertPin`): first connect stores the leaf SHA-256, a different
   certificate is refused before CONNECT is sent (so the access code never goes to it),
   `forget` removes it. Tests with two throwaway certs from `openssl` (skipped if missing).
3. `lib/snaphouse/bambu.py` state: config loading with mode checks, report parsing,
   delta merge, state machine (Finished and Failed persist until the next print, persisted
   in `printer-state.json`), urgent window, offline after 5 minutes of silence, block output.
4. Reader thread plus `boards.py` integration: `printer.json` absent means `data: null`;
   republish on change; reader failure never touches other blocks.
5. CLI `snaphouse printer setup|probe|forget-cert|status` (`lib/snaphouse/printer.py`,
   `bin/snaphouse` dispatch). Hidden prompts through an injectable `getpass`.
6. Role, unit, verify check, AGENTS.md (outbound note and a "Printer reader" section),
   contract in `docs/cross-repo-features.md`.
7. Full suites, lint, review.
