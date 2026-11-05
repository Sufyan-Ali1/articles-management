# Automatic JSON-LD

The backend is the article graph authority. GET /api/v1/articles/{slug} keeps
its existing data envelope and schema property, now calculated from saved
published article data. Admin API schema input/output remains compatible; old
stored JSON-LD is not merged into public output. Generated graphs are not saved.
No database migration, external generation API, or schema editing is needed.

Configuration: backend app/publication.json is authoritative. Run
`python scripts/sync_publication.py ../articles_website` after changes and add
`--check` to verify parity. Both repositories include the artifact for independent
builds. Production SITE_URL must match its origin. The package includes this JSON.

The Next.js article page renders the returned graph through safeJsonLd in a
server script. Existing metadata generation stays intact. Breadcrumbs include
the same first active category as visible navigation and the article itself.
Existing collection/about graphs share website and publisher identities.

Verified logo: https://askandexplore.com/images/brand/ae-mark.svg (200, SVG).
Editorial profile: https://askandexplore.com/authors/editorial-team (404).
profileEnabled stays false; deploy the profile, verify substantive public HTML,
then enable and synchronize configuration before deploying both services again.

There are no structured video, FAQ, product, or recipe fields. These optional
types are intentionally omitted. Individual authors lack profile URLs; their
UUID-based identities and names are used without fabricated profile links.

Deploy backend first, then website, then dashboard. Existing revalidation handles
publication and slug changes. Verify live canonical/schema agreement after an
edit. Use Schema.org Validator and Google Rich Results Test on deployed pages;
local tests are not a substitute for these external validation tools.
Google Article guidance has no required properties; recommendations are included
when real values exist. FAQ rich results were discontinued in May 2026.

References:

- https://developers.google.com/search/docs/appearance/structured-data/article
- https://developers.google.com/search/docs/appearance/structured-data/breadcrumb
- https://developers.google.com/search/docs/appearance/structured-data/profile-page
- https://schema.org/BlogPosting

## Implementation files

Backend: `app/publication.json`, `app/services/structured_data.py`,
`app/api/v1/articles.py`, `scripts/sync_publication.py`, `pyproject.toml`,
`tests/test_structured_data.py`, and this document.

Website: `src/lib/publication.json`, `src/lib/config.ts`,
`src/lib/seo/structured-data.ts`, `src/lib/seo/article.ts`,
`src/lib/seo/editorial-team.ts`, `src/app/articles/[slug]/page.tsx`,
`src/components/authors/editorial-profile.tsx`,
`tests/unit/automatic-schema.test.ts`, `tests/unit/article-seo.test.ts`,
`tests/unit/editorial-team.test.tsx`, and this document.

Dashboard: `src/features/articles/editor-fields.tsx`,
`src/features/articles/validation.ts`, `src/features/articles/validation.test.ts`,
and `src/types/api.ts`.

## Verification results

Backend focused tests: 62 passed, 1 skipped (requires disposable TEST_DATABASE_URL).
Website unit suite: 129 passed; additional server serialization check passed in a
focused 4-test run. Dashboard suite: 92 passed; additional payload regression
passed in a focused 9-test run. Website and dashboard type checks, lint, and
production builds passed. Chromium SEO/editorial end-to-end suite: 6 passed,
including raw server HTML metadata/schema checks. E2E fixtures were updated in
`tests/e2e/mock-api.mjs`, `tests/e2e/seo.spec.ts`, and
`tests/e2e/editorial-team.spec.ts` for the generated graph and profile gate.

External Schema.org Validator / Rich Results Test submissions and deployed
schema verification remain outstanding. No production data or migrations were
modified.
