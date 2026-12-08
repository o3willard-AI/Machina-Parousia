# Changelog

Notable capability changes to Machina Parousia. The capability guides in
`docs/capabilities/` are the authoritative reference; this file records what
changed and when, so an attached or newly-joined agent can see what the system
can do now and what is new.

## 2026-12-08 — HTML email, calendar introspection, id disambiguation

- **Email — outbound HTML** (`send_email`): new optional `html_body` param.
  Sends `multipart/alternative` (plain `body` + sanitised `text/html`). The
  HTML is sanitised before it becomes a MIME part — `script`/`style`/`iframe`/
  `object`/`embed`/`form` subtrees, `on*` handlers and `javascript:` URLs are
  stripped (stdlib `html.parser`, no new dependency). `body` stays required as
  the plain-text fallback. Composes with `ics`. ([#52], [#53])
- **Email — inbound HTML** (bug fix): HTML-only inbound mail no longer stores an
  empty body. The `body_html` column is now populated from the `text/html`
  part, and a `body_text` is derived (tag-stripped) when no plain part exists —
  so confirmation/verification links are recoverable and double opt-in
  completes. ([#51])
- **Email — id disambiguation** (trap fix): the inbox tools (`read_message`,
  `mark_read`, `archive`, `delete`) now take `id` (the `id` field `check_inbox`
  returns), and `send_email`'s `message_id` is documented as the RFC822
  Message-ID of the sent message — **not** an inbox id. ([#54])
- **Temporal — `list_events`** (new tool): list every calendar event with no
  time window — far-future and past included — returning short ids (`e3`) that
  `cancel_event` accepts directly. Optional `status` filter and a `limit`
  (default 100, cap 500). ([#55])

## 2026-12-07 — Calendar invites, `.ics` ingest, window-aware consideration

- **Email / Temporal — stale descriptions corrected**: `schedule_event` no
  longer claims to return `.ics`/Google/MS Graph exports (it returns
  `{scheduled, event_id, title, conflicts}`; export is the `parousia-guard
  temporal export` CLI); `send_email` rate limit documented as 20/hr per
  account (was 100/hr). ([`14beb81`], [`c09e869`])
- **Email — inbound `.ics` ingest** (bug fix): `text/calendar`/`.ics` MIME
  parts in inbound mail are now parsed and ingested into the recipient's
  calendar (the extraction was previously orphaned and never wired).
  ([`6e7a8f8`])
- **Email — calendar invites** (`send_email` `ics`): sending an invite now also
  schedules the event on the **sender's** own calendar and returns its
  `event_id` (short form), so an invite is no longer fire-and-forget — the
  sender can verify or `cancel_event` its own copy. Re-sending the same UID
  resolves to the existing event (idempotent). ([#45])
- **Temporal — window-aware consideration** (bug fix): `get_temporal_context`'s
  "N upcoming event(s)" count now matches the active mode's render window — it
  can never exceed the events the DSL actually shows, and a far-future event is
  counted in no mode. ([#46])

[#45]: https://github.com/o3willard-AI/Machina-Parousia/pull/45
[#46]: https://github.com/o3willard-AI/Machina-Parousia/pull/46
[#51]: https://github.com/o3willard-AI/Machina-Parousia/pull/51
[#52]: https://github.com/o3willard-AI/Machina-Parousia/pull/52
[#53]: https://github.com/o3willard-AI/Machina-Parousia/pull/53
[#54]: https://github.com/o3willard-AI/Machina-Parousia/pull/54
[#55]: https://github.com/o3willard-AI/Machina-Parousia/pull/55
[`6e7a8f8`]: https://github.com/o3willard-AI/Machina-Parousia/commit/6e7a8f8
[`14beb81`]: https://github.com/o3willard-AI/Machina-Parousia/commit/14beb81
[`c09e869`]: https://github.com/o3willard-AI/Machina-Parousia/commit/c09e869
