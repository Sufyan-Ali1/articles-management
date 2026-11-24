# Backend optimization implementation and operations report

## Scope and operating assumptions

The owner confirmed one Render instance, one Uvicorn worker, all schedule changes
through this API, and an always-running backend. The timer scheduler and local
cache depend on that topology. No Redis, paid scheduling service, new index,
schema migration, production data change, deployment or production configuration
change is introduced by this implementation.

Existing editorial permissions, consumer authentication, private HTTP `no-store`
policy, transactional audit records, media deletion safeguards and existing API
response shapes remain in place. The two public projection APIs are additive.

## Phase 1: database activity

- Docker liveness now calls `/health` without SQL. `/ready` still executes
  `SELECT 1` for explicit database diagnostics. Render's separately configured
  health-check path must also be reviewed; changing Docker does not configure
  Render's HTTP probes or third-party uptime monitors.
- Timer mode reads the earliest durable scheduled deadline on startup. With no
  schedules it waits on an in-memory event without polling PostgreSQL. While
  waiting for a future deadline it only checks the wall clock, at most every
  30 seconds, without SQL. Schedule/status/deletion commits wake it immediately.
  At a deadline it drains overdue work in bounded batches.
- Scheduling data stays in PostgreSQL. Restarted workers immediately reconcile
  overdue records. A suspended host checks the deadline on resume. A stopped or
  sleeping Render process cannot independently wake itself: recovery occurs on
  resume/startup. Always-running hosting is required for on-time publication.
- Existing row locks, transaction-scoped advisory locks, publication validation
  and post-lock status/deadline checks remain. Concurrent stale selections cannot
  publish a record twice or bypass a committed cancellation/reschedule.
- Invalid due articles remain private and scheduled for repair/retry. A bounded
  in-memory exclusion set lets other overdue articles progress instead of letting
  the first invalid batch monopolize every iteration. Global failures use capped
  exponential backoff with jitter; article failures are deferred by the existing
  scheduler interval. Backoff does not silently mark work successful or discard it.
- Cloudinary cleanup now waits six hours by default. A failed sweep has up to
  three attempts with capped, jittered backoff, then waits for the next normal
  interval. Grace periods, shared reference validation, deletion-pending state,
  external invalidation and retryable deletion state remain intact.

No publication timing guarantee was relaxed. Healthy timer mode wakes at the
actual deadline rather than waiting for the next 30-second database poll.
Database/provider outages, process downtime and invalid publication references
can still delay completion, as before. Publication/withdrawal API traffic should
be monitored for contention during large overdue backlogs.

## Phase 2: process-local public caching

The cache stores validated DTOs as JSON with aliases preserved. Each hit returns
an independently validated DTO, avoiding mutable ORM/session sharing. A warm
consumer-authenticated hit checks no database connection out. Authentication runs
before lookup. Staff taxonomy reads bypass it; admin/auth/submission behavior and
HTTP `no-store` protections are unchanged.

Defaults: 512 entries, 16 MiB serialized payload budget, 64 concurrent tracked
fills; article detail TTL 60 seconds, common listings 30 seconds, taxonomy 300
seconds. Metadata/key/object overhead is additional but entry/fill counts are
bounded. Oversized results and excess distinct fills bypass caching. Search and
article/taxonomy pages beyond page 10 bypass caching. Errors and missing resources
are not stored. LRU eviction, expiry and per-key request coalescing prevent
unbounded storage and common duplicate cache fills.

ORM commit hooks clear the public generation after successful public-content
changes and before service code calls Next.js revalidation. Rollbacks do not
invalidate. Old in-flight fills cannot populate the current generation or attract
post-commit readers. Existing already-running requests may complete using their
pre-commit snapshot, as with uncached concurrent reads.

Publication, scheduled publication, published edits/slug changes, withdrawal,
archival, deletion, taxonomy edits and author-profile edits invalidate public
DTOs. Draft-only edits avoid unnecessary public eviction. Global eviction is
intentionally conservative for the initial small deployment. View-count changes
from analytics are visible after TTL expiry; analytics reports remain uncached.

Next.js revalidation still runs after commit. Failed deliveries enter a bounded
in-memory queue with jittered exponential retry, with three total delivery
attempts by default. The worker waits for queue items and performs no database
polling. Overflow, exhaustion and interruption are logged. This is best-effort,
not durable: process loss can lose retries, and disabled webhooks still deliver
nothing. Finite frontend TTLs remain necessary. Do not claim guaranteed instant
frontend withdrawal during network outages; durable delivery would require a
separate design. No new paid service was chosen.

## Phase 3: query and connection changes

Media reconciliation uses known references from the just-saved article. Adding
or keeping images no longer reads every article's HTML. Only references whose
last use may have been removed require a shared-reference check. That exact
legacy-HTML check is streamed in batches and stops when its targets are found.
Cleanup uses the same target-limited check. It may still scan all HTML when an
image is truly unused. Removing that necessary fallback safely would require a
transactionally maintained media-reference table and a reviewed backfill/schema
migration; a substring shortcut can miss HTML entity-encoded URLs and is unsafe.

Analytics committed duplicates have a narrow, non-locking existence fast path
that verifies the article remains published. New/concurrent events retain the
unique event-ID conflict guard and atomic counter update. Attribution selection
is unchanged. The locked article read loads only its ID, not HTML/JSON-LD.
Grouped reports select only columns used by their CTEs. No indexes were added and
no claims about production execution plans or CU savings are inferred from tests.

Neon `-pooler` hostnames automatically use transaction-scoped timeout setup:
`SET LOCAL` at each transaction replaces unsupported startup timeout GUCs. Other
proxies can explicitly set `DB_TRANSACTION_POOLER=true`; setting it false restores
the previous direct-session setup. Verified TLS, bounded app pooling, pre-ping,
connection/command timeouts, rollback cleanup and the existing prepared-statement
behavior remain. Pool sizes are not reduced without usage evidence. Exact Neon
PgBouncer reconnect/prepared-statement behavior still requires staging validation;
the local test validates PostgreSQL transaction-local timeout application.

Alembic optionally reads `MIGRATION_DATABASE_URL`, otherwise falling back to
`DATABASE_URL` for compatibility. Supply a **direct** asyncpg URL and migration
role to migration jobs. Do not expose migration credentials to the web service
unless operationally required. No migration file or database index was added.
An existing migration file has formatting-only normalization.

## Additive endpoint contracts and required frontend integration

Both endpoints require the existing server-only `X-API-User` and `X-API-Key` pair.
They keep `Cache-Control: no-store` over HTTP and cache their public DTOs internally.

### GET /api/v1/public/category-summaries

Parameters: `page` (default 1), `page_size` (default/max 100).
Returns the normal `Page` envelope with `data` records:

```json
{"id":"uuid","slug":"hardware","article_count":12,"featured_image":"https://example.com/image.webp","featured_image_alt":"Example"}
```

Only active categories are included, sorted by name/UUID. Counts include only
direct membership in published articles; the preview is the newest published
article by publication time/UUID and can have no image. Empty categories return
zero and null preview values. A bounded category page is selected before grouping
memberships; no article HTML or full relationships are loaded. A cold page uses
two SQL queries; warm pages use zero.

Frontend work, intentionally not performed in this backend change:

1. Add typed schema/client helpers and tag these requests with `articles` and
   `categories` in the existing frontend cache.
2. Replace per-category `getArticles({category, page_size:1})` calls in
   `src/components/categories/categories-content.tsx` with category-summary pages.
3. Use the same summaries to decide populated category sitemap entries in
   `src/app/sitemap.ts`; keep direct-membership semantics and fail on upstream
   errors rather than turning failures into empty successful archives.

### GET /api/v1/public/sitemap

Parameters: `page_size` (default 500, max 1000), optional UUID `after` cursor.
Returns:

```json
{"data":{"items":[{"id":"uuid","slug":"example","published_at":"...","updated_at":"..."}],"next_cursor":null}}
```

Only published articles appear. Fetch the next page with `after=next_cursor` until
null. No full HTML, taxonomy/author hydration, exact-count query or deep offset is
needed. It uses one cold SQL query and zero on warm hits. Pagination is not a
cross-request snapshot during concurrent publication/withdrawal; regenerate
through existing invalidation and finite TTLs. Do not publish incomplete XML on
an API failure. In `src/lib/api/client.ts`, replace the old summary-page traversal
in `getSitemapArticles()` with this cursor traversal; preserve cache tags. Keep
canonical URL generation, XML serialization, metadata and SEO logic unchanged.

The backend's `openapi.json` includes the additive contracts. Old endpoints remain
available so frontend adoption can happen separately and roll back independently.

## Phase 4: observability and validation

Completion logs add resolved route templates (never raw slugs or query strings),
request-local SQL execution counts, pool size/checked-out/overflow gauges and
process cache entries/bytes/hits/misses/coalesced fills. Counts measure SQLAlchemy
cursor executions, including transaction-local setup; driver-internal pre-pings,
wire-level protocol messages and other background tasks are not request query
counts. Shared cache-fill SQL belongs to its owning request. SQL text, parameters,
credentials, cookies and submission bodies are never added to logs.

The regression suite covers cache coalescing, generation races, bounds, errors,
cancellation, zero-query warm reads, consumer authentication, HTTP cache policy,
rollback/invalidation ordering, schedule signals, idle timer behavior, concurrent
publication, overdue/startup recovery, projections, withdrawal, duplicate analytics,
media shared-reference/entity decoding safeguards, and transaction-local timeouts.
Existing integration tests continue covering editorial permissions, scheduling
cancellation, authentication, sanitization, attribution and publication workflows.
The old schema integration assertion was updated to include already-existing
migrated tables, and the disposable fixture now truncates media assets too.

Final database validation: **236 passed, zero skipped**, in 25.66 seconds on
Python 3.12.15 / PostgreSQL 17. Alembic upgraded only the disposable database and
its metadata drift check passed. Ruff lint, formatting (117 files) and strict mypy (68 application files) all
passed under Python 3.12 with writable `/tmp` caches. `git diff --check` also
passed. No downgrade was needed or performed. The disposable PostgreSQL container
was stopped and automatically removed after validation. Tests used a newly
created isolated local PostgreSQL 17 container/database ending in `_test`, with
explicit approval to run the existing Alembic migrations there. No production
connection or production migration was used. Python 3.12.15 came from the existing
local test image; its missing pinned Pillow 13.0.0 dependency was installed only
inside ephemeral containers.

## Configuration

All new settings are documented in `.env.example`; private `.env` was untouched.

| Setting | Default / purpose |
|---|---|
| ARTICLE_SCHEDULER_MODE | timer; poll restores legacy reconciliation |
| ARTICLE_SCHEDULER_ENABLED | existing true; do not disable if schedules are required |
| ARTICLE_SCHEDULER_INTERVAL_SECONDS | existing 30; poll interval/article failure deferral |
| MEDIA_CLEANUP_INTERVAL_SECONDS | 21600; six-hour normal sweep |
| MEDIA_CLEANUP_RETRY_SECONDS | 60; first failed-sweep retry delay |
| BACKGROUND_MAX_BACKOFF_SECONDS | 300; scheduler/global and media retry cap |
| PUBLIC_CACHE_ENABLED | true; bypass toggle |
| PUBLIC_CACHE_MAX_ENTRIES / MAX_BYTES / MAX_FLIGHTS | 512 / 16777216 / 64 |
| PUBLIC_CACHE_ARTICLE_TTL / LISTING_TTL / TAXONOMY_TTL | 60 / 30 / 300 seconds; zero disables that family |
| NEXTJS_RETRY_ATTEMPTS / QUEUE_SIZE / BASE_SECONDS | 3 / 128 / 1; attempts includes initial delivery |
| DB_TRANSACTION_POOLER | unset: auto-detect Neon; optional explicit true/false |
| MIGRATION_DATABASE_URL | optional direct migration connection; web URL fallback |

Existing Next.js URL/secret/enabled settings still need to be valid; local defaults
do not prove production revalidation is enabled.

## Deployment and rollback procedures (not executed)

1. Review the diff and deploy to staging with one instance/worker. Keep
   `PUBLIC_CACHE_ENABLED=false` and `ARTICLE_SCHEDULER_MODE=poll` for an initial
   compatibility baseline. Confirm all existing migrations are already applied;
   this change requires none. Never automatically run production migrations.
2. Validate timeout behavior through the actual Neon pooler, including suspend/
   resume, reconnect, cancellation and prepared statements. Configure migration
   jobs separately with a direct URL. Observe errors before changing pool sizes.
3. Set Docker and Render frequent liveness to `/health`; retain deliberate `/ready`
   dependency diagnostics. Enable timer mode and verify startup, future deadlines,
   earlier rescheduling, cancellation and overdue recovery. Avoid overlapping old
   and new workers when cutting over: drain the old process before accepting new
   schedule writes, since in-process events do not cross deployment generations.
4. Enable public caching and verify commit eviction before frontend regeneration,
   including old/new slugs, unpublish/delete, taxonomy and author changes. Confirm
   webhooks are enabled and the frontend's finite fallback TTL is acceptable.
5. Adopt new frontend projection endpoints independently. Verify sitemap URLs,
   last-modified dates, direct category membership and failure behavior.
6. Compare equivalent traffic windows for Neon CU-hours, active time/CU size,
   wakeups, query execution time, Render CPU/memory, p95 latency, SQL per request,
   cache outcomes, pool saturation, publication lag and invalidation delivery.
   During a quiet window with no schedules due, the timer should execute no
   recurring SQL and Neon should be able to suspend after its configured timeout.
   Analytics and explicit DB diagnostics can still legitimately wake it.

Rollback without a schema/data rollback:

- Set `PUBLIC_CACHE_ENABLED=false` to bypass cached reads.
- Set `ARTICLE_SCHEDULER_MODE=poll` and the previous interval (30 seconds) to restore
  periodic reconciliation. Keep durable schedule records unchanged.
- Set `MEDIA_CLEANUP_INTERVAL_SECONDS=900` to restore the old cleanup cadence.
- Set `NEXTJS_RETRY_ATTEMPTS=1` to restore one HTTP delivery attempt.
- Revert frontend helpers to the still-supported old APIs independently.
- For connection issues, retain the previous reviewed configuration; do not turn
  verified TLS off or send direct-session startup GUCs to a pooler blindly.
- Redeploy the prior code version if necessary. No new schema needs downgrading.

## Changed files

- Phase 1: `Dockerfile`, `app/services/scheduling.py`, `app/services/media.py`,
  `app/main.py`, `app/core/config.py`, commit wakeup hooks in `app/db/lifecycle.py`.
- Phase 2: `app/core/cache.py`, `app/db/lifecycle.py`, `app/api/dependencies.py`,
  article/classification routes, `app/integrations/nextjs.py`, lifecycle wiring.
- Phase 3: `app/services/articles.py`, `app/services/media.py`,
  `app/services/analytics.py`, `app/api/v1/public.py`, `app/schemas/public.py`,
  `app/db/session.py`, `alembic/env.py`, generated `openapi.json`.
- Phase 4: `app/core/observability.py`, `app/core/middleware.py`,
  `tests/test_optimization.py`, adjusted analytics/media/referrer mocks,
  `tests/test_integration.py`, `tests/conftest.py`, `.env.example`, `README.md`,
  this report. `0004_media_deletion_pending.py` has formatting-only normalization.

Remaining limits: single-process coordination, volatile webhook retries, necessary
legacy HTML removal scans, real pooler validation and unmeasured production cost
impact. Redis and new indexes remain deferred until evidence justifies them.
