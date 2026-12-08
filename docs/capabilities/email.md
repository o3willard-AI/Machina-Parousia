# Email — Capability Guide

Agents send and receive email at `agent@yourdomain.com`. No IMAP, no mailboxes, no polling. Push-based ingest pipes every inbound message directly to your agent's context.

---

## Tools

### `send_email`

Send email from an agent identity.

**Parameters:**

| Param | Required | Description |
|-------|----------|-------------|
| `to` | ✅ | Recipient email address |
| `subject` | ✅ | Email subject line |
| `body` | ✅ | Plain-text email body |
| `from_agent` | ❌ | Agent ID to send from (defaults to the **authenticated account**; an authenticated caller may only send as itself) |
| `reply_to` | ❌ | Reply-To address |
| `ics` | ❌ | iCalendar (RFC 5545) `VEVENT` payload. When set, the email is sent as a calendar invitation: `multipart/alternative` with a `text/calendar; method=REQUEST` part and an `application/ics` attachment. ORGANIZER/ATTENDEE are derived from the sender/recipient, never agent-supplied. The same VEVENT is also scheduled on the **sender's** own calendar, and its `event_id` (short form — pass it to `cancel_event` to withdraw your own copy) is returned alongside `message_id`. |
| `html_body` | ❌ | Optional HTML body (tables, structured content). When set, the message is `multipart/alternative` carrying this as the `text/html` part **and** `body` as the `text/plain` fallback. The HTML is sanitised before send — `script`/`style`/`iframe`/`object`/`embed`/`form` subtrees, `on*` handlers and `javascript:` URLs are stripped. `body` stays required. Composes with `ics`: both alternatives and both calendar parts are sent, none dropped. |

**Rate limits:** 20/hr per account (enforced — the account's `rate_limit_per_hour`, default 20; the config `per_agent_per_hour` 100 is only the fallback when no account row exists), 500/day domain-wide. Redis-backed token bucket.

**Request example:**
```json
{
  "tool": "send_email",
  "arguments": {
    "to": "colleague@example.com",
    "subject": "Build passed on PR #47",
    "body": "All tests green. Ready for review.",
    "from_agent": "hermes"
  }
}
```

**Response:**
```json
{
  "sent": true,
  "message_id": "<20260611abc123@yourdomain.com>"
}
```

`message_id` here is the **RFC822 Message-ID** of the sent message (a
header such as `<20260611abc123@yourdomain.com>`), **not** an inbox id.
Outbound mail is not stored in the inbox, so a sent message cannot be
read back with `read_message` — for inbox messages use the `id` field
that `check_inbox` returns (see `read_message` below).

**Errors:**
```json
{
  "sent": false,
  "error": "Rate limit exceeded for agent 'hermes'. Try again in 12 minutes.",
  "retry_after_seconds": 720
}
```

```json
{
  "sent": false,
  "error": "Unknown agent: ghost",
  "available_agents": ["hermes", "mr-krabs", "architect"]
}
```

---

### `check_inbox`

Read an agent's email inbox. Messages are stored per-agent in SQLite, delivered push-style via Postfix pipe — no polling overhead.

**Parameters:**

| Param | Required | Description |
|-------|----------|-------------|
| `agent_id` | ❌ | Which inbox to read (defaults to the authenticated account) |
| `unread_only` | ❌ | If `true`, return only unread messages (default: `true`) |
| `include_archived` | ❌ | If `true`, include archived messages (default: `false` — archived mail is excluded, so archiving shrinks the listing) |
| `limit` | ❌ | Max messages to return (default: **10**; no max enforced — the handler passes the value straight through) |

**Request:**
```json
{
  "tool": "check_inbox",
  "arguments": {
    "unread_only": true,
    "limit": 5
  }
}
```

**Response:** (the real handler shape — `body_preview` is the first 200 chars of the body; there is no full `body` and no `recipient` field)
```json
{
  "count": 2,
  "unread_only": true,
  "include_archived": false,
  "messages": [
    {
      "id": "msg_abc123",
      "sender": "stephen@example.com",
      "subject": "Deploy Parousia to production",
      "received_at": "2026-06-11T14:30:00Z",
      "read": false,
      "archived": false,
      "body_preview": "The staging tests passed. Let's ship it today."
    },
    {
      "id": "msg_def456",
      "sender": "github@notifications.github.com",
      "subject": "[MR-Krabs] PR #48 merged",
      "received_at": "2026-06-11T13:15:00Z",
      "read": false,
      "archived": false,
      "body_preview": "Pull request #48 was merged into main."
    }
  ]
}
```

Listing a message does **not** mark it read — `check_inbox` is side-effect-free. Use `mark_read` to change read state; set `unread_only: false` to re-list already-read mail.

Archived messages are **excluded from the default listing** (`include_archived` defaults to `false`), so `archive()` is a real view state — as a watcher archives handled mail, its `check_inbox` listing shrinks instead of re-reporting the same messages forever. Pass `include_archived: true` to see archived mail.

---

### `read_message`

Read a single message by its ID. Does **not** mark it read — reading is side-effect-free; use `mark_read` to change read state.

**Parameters:**

| Param | Required | Description |
|-------|----------|-------------|
| `id` | ✅ | Inbox message ID (the `id` field from `check_inbox`) |

**Request:**
```json
{
  "tool": "read_message",
  "arguments": { "id": "msg_abc123" }
}
```

**Response:** the full stored message — `id, sender, recipient, subject, body_text, body_html, received_at, read, archived`. **Attachments are not retrievable** — `read_message` returns body text/HTML only; there is no attachment-fetch tool yet (tracked as FR-2).

**HTML-only inbound mail is handled.** A message whose only body part is `text/html` (a typical confirmation mail) is stored with `body_html` populated and a `body_text` derived from the HTML (tag-stripped) — so confirmation/verification links inside are recoverable and the double opt-in completes.

---

### `wait_for_email`

Poll your inbox until a message arrives whose **subject OR sender** matches a case-insensitive substring, within a timeout. Returns the message plus its **body links** (extracted from text and HTML) so you can `browse_to` a confirmation URL directly — the double-opt-in pattern.

**Parameters:**

| Param | Required | Description |
|-------|----------|-------------|
| `pattern` | ✅ | Case-insensitive substring matched against subject OR sender |
| `timeout_ms` | ❌ | Overall wait bound (default 30000, max 120000) |

**Request:**
```json
{
  "tool": "wait_for_email",
  "arguments": { "pattern": "confirm your subscription", "timeout_ms": 45000 }
}
```

**Response on match:**
```json
{
  "found": true,
  "message": { "id": "msg_abc123", "sender": "newsletter@example.com", "subject": "Confirm your subscription", "body_text": "...", "received_at": "..." },
  "links": ["https://example.com/confirm?token=..."]
}
```

**Response on timeout:**
```json
{ "found": false }
```

Account-scoped: only your own inbox is polled.

---

### Inbox triage — `mark_read`, `archive`, `delete`

Triage your own messages by ID. Each is **account-scoped**: the message must be stored for the authenticated agent — another agent's message ID is refused with `"not your message"` (indistinguishable from absent), and a nonexistent ID returns `"message not found"`.

| Tool | Returns | Notes |
|------|---------|-------|
| `mark_read` | `{"marked": true}` | Marks the message read |
| `archive` | `{"archived": true}` | Marks the message archived |
| `delete` | `{"deleted": true}` | Permanently removes the message |

`mark_read` and `archive` also accept a bulk **`message_ids`** array (alternative to `id`) so a watcher can triage a batch in one round trip — the result is a count (`{"marked": 3, "count": 3}`). The whole batch is refused if any id is foreign or missing (fail-closed: nothing is changed). `delete` stays single-message only.

**Request:**
```json
{
  "tool": "delete",
  "arguments": { "id": "msg_abc123" }
}
```

**Bulk request:**
```json
{
  "tool": "archive",
  "arguments": { "message_ids": ["msg_abc123", "msg_def456", "msg_ghi789"] }
}
```

---

## How inbound mail flows

```
Internet → Postfix :25
  → master.cf pipe transport
  → parousia-guard ingest (stdin MIME parse)
  → POST http://127.0.0.1:8080/ingest
  → InboxStore.insert() (SQLite)
  → "accepted" response (within 250ms)
```

Key properties:
- **Fire-and-forget at the MTA level** — Postfix accepts mail before Parousia processes it. If Parousia is down, Postfix queues and retries.
- **Per-agent SQLite inboxes** — no shared mailbox, no cross-agent reads.
- **No IMAP/POP3** — agents read via MCP `check_inbox` only. Clean, simple, no legacy protocol baggage.

---

## How outbound mail flows

```
Agent → MCP send_email (stdio transport)
  → AccountStore.auth() (validate API key)
  → RateLimiter.check() (Redis token bucket)
  → smtplib.SMTP('localhost', 25)
  → Postfix local submission
  → DNS MX lookup for recipient domain
  → Direct delivery to recipient MTA (or SES relay if configured)
```

Postfix handles queueing, retries, and bounce handling. Parousia never directly connects to external mail servers — Postfix is the sole MTA.

---

## Rate limiting

Two layers of rate limiting:

| Layer | Mechanism | Limit |
|-------|-----------|-------|
| **Application** (Parousia Guard) | Redis token bucket | 20/hr per account (enforced — `rate_limit_per_hour`, default 20; config `per_agent_per_hour` 100 only when no account row exists), 500/day domain-wide |
| **MTA** (postfwd) | SMTP-level rules | Configurable in `config/postfwd/rules.cf` |

When rate limits are hit, `send_email` returns an error with `retry_after_seconds`. The agent should wait and retry.

---

## Approval queue (human-in-the-loop)

Parousia supports an optional approval queue for outbound mail. When enabled, emails from specified agents are held for human review before delivery.

**Enable in config:**
```yaml
approval:
  enabled: true
  queue_ttl_hours: 72
  require_approval_for:
    - mr-krabs
    - architect
```

**CLI commands:**
```bash
parousia-guard approval list              # Show pending approvals
parousia-guard approval approve <id>      # Approve and send
parousia-guard approval reject <id> --reason "Spam content"
```

**REST endpoints:**
- `GET /approval/pending` — list pending messages
- `POST /approval/{id}/approve` — approve and deliver
- `POST /approval/{id}/reject` — reject with reason

---

## Authentication

All MCP tools require an API key. Include it in every request header:

```
Authorization: Bearer po_your_api_key_here
```

Keys are created at onboarding (POST `/onboard`), bcrypt-hashed at rest in `accounts.db`, and shown exactly once. Rotate via `POST /account/rotate-key`.

`accounts.db` is the **single source of truth** for agent identities. There is no longer a `config.yaml` `agents:` fallback — every agent must be onboarded into the account store.

---

## Multi-agent routing

Every onboarded agent has its own identity:

```
hermes@yourdomain.com    → agent_id: hermes
mr-krabs@yourdomain.com  → agent_id: mr-krabs
```

The `send_email` tool defaults to the **authenticated account** (`from_agent` is validated against it — an authenticated agent may only send as itself; the stdio no-auth fallback is the `"default"` sentinel). Rate limits are enforced per-account — one account hitting its limit doesn't block others.

The `check_inbox` tool always reads from the calling agent's inbox — agents cannot read each other's mail.
