# QR generator backend integration

The first release generates static QR codes entirely in the browser. The backend
collects usage metadata and exposes reports; it does not generate, save or scan QR
images. There are no upload/storage dependencies or new environment variables.
URL, text, Wi-Fi, contact (vCard), email, phone, SMS and WhatsApp are supported
analytics types. The website must implement encoding, previews, validation,
contrast/readability safeguards, logo limits and PNG/SVG exports.

## Deployment

Apply `alembic upgrade head` before deploying the new API. Migration
`0008_tool_usage_events` adds an independent table and indexes; article analytics
are unchanged. Configure the existing `ANALYTICS_INGEST_SECRET` (at least 32
characters), plus the existing API consumer credentials. Missing analytics secret
disables ingestion with HTTP 503. No database migration has been run on production
as part of this change.

## Ingestion

`POST /api/v1/analytics/tool-events` returns HTTP 204, including for a duplicate
event. The website's server gateway must add `X-API-User`, `X-API-Key` and
`X-Analytics-Key`. These secrets must never reach browser code. Reuse the existing
server-managed anonymous session mechanism, validate browser origin and apply
visitor rate limits in that gateway. Honor the website's tracking preferences.
Analytics failures must never prevent generation or download.

Example generation event:

```json
{
  "event_id": "f722cad8-a89f-457f-8b0b-c34059362926",
  "session_id": "72c0cb27-7c12-4df8-9469-3b4ed0a9e065",
  "operation_id": "ae0feb95-e148-40c3-b171-b2bed2af1295",
  "tool": "qr-generator",
  "action": "generated",
  "qr_type": "url",
  "settings": {
    "foreground": "#000000",
    "background": "#ffffff",
    "size": 1024,
    "error_correction": "M",
    "margin": 4,
    "has_logo": false
  },
  "duration_ms": 42
}
```

- `opened`: once when the tool is opened. `qr_type` is optional; operation,
  settings, duration, download format and error code are omitted.
- `generated`: after an explicit successful Generate action. Require operation
  ID, QR type and effective settings. Do not send on every live-preview update.
- `download_clicked`: require operation ID, QR type, effective settings and
  `download_format` (`png` or `svg`). This measures an interaction, not a confirmed
  file save. Reuse the generation's operation ID; use a new event ID per click.
- `failed`: require operation ID, QR type and `error_code`. Codes:
  `invalid_input`, `capacity_exceeded`, `generation_failed`, `download_failed`,
  `logo_invalid`. Never send raw exception strings. Settings are optional.

Reuse the same event ID and payload for retries. A PostgreSQL unique constraint
makes concurrent retries idempotent. A newly finalized generation gets a new
operation ID. Events are browser-reported telemetry: operation IDs are correlation
keys, not proof of processing, and downloads do not require a prior stored event
because telemetry can be lost or delivered out of order.

Settings: six-digit hexadecimal colors, PNG size 128–4096 pixels, error correction
L/M/Q/H and margin 4–16 modules. Logos require H error correction. Defaults match
the example. The frontend must send effective settings, including any automatic
adjustments. The API validates metadata bounds; it does not verify scan quality.
Duration, if supplied for generated/failed, is 0–3,600,000 milliseconds.

Unknown fields are rejected at both top level and within settings. Never send QR
text/URLs, passwords, SSIDs, contact data, email/SMS/WhatsApp messages, phone
numbers, logo files, filenames, or arbitrary metadata. No uploaded files or user
IP addresses are stored in this table. Server receive time is authoritative.

Rate limits follow the existing in-process limiter: 6,000 events/minute globally
and 120/minute per session, returning HTTP 429 with Retry-After. These limits are
per application process; distributed deployments require shared enforcement at
the gateway or a shared limiter.

## Admin reports

`GET /api/v1/admin/analytics/tools` requires a staff bearer token (admin/editor;
authors are forbidden). Responses are non-cacheable and use `{ "data": ... }`.

Filters: timezone-aware `start` (inclusive), `end` (exclusive), `tool`, `action`,
`qr_type`, `download_format`, `error_code` and `has_logo`. Default window: last 30
days; maximum: 366 days. Pagination: `page`, `page_size` (1–100).

`group_by`: `tool`, `action`, `qr_type` (default), `day` (UTC), `download_format`,
`error_code`, `has_logo`, `error_correction`, or `size`. Missing dimensions are
reported as `(none)`. Groups sort by descending events then key.

Totals and each group include `events`, `sessions`, `opens`, `generations`,
`download_clicks`, and `failures`. Totals respect every filter and remain available
on empty pages. `sessions` counts distinct anonymous session IDs, not people;
group session counts must not be summed to calculate overall distinct sessions.
No scan counts or guaranteed success/conversion rates are inferred from these
events. An opened event does not imply an attempted generation.

Example: `/api/v1/admin/analytics/tools?group_by=qr_type&action=generated`.
Raw events remain until removed under the site's operational retention policy;
this release does not silently schedule deletion or create long-term aggregates.
