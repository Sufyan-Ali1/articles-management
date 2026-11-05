# Blog keywords

Articles support `primary_keywords` and `secondary_keywords` as separate lists of strings:

```json
{
  "primary_keywords": ["laptop repair"],
  "secondary_keywords": ["repair guide", "spare parts"]
}
```

Send these fields with `POST /api/v1/articles` or `PATCH /api/v1/articles/{id}`. Both lists default to `[]` when creating a blog. On updates, omitted fields are preserved; send `[]` to clear a list. Null, blank keywords, and comma-separated strings are rejected. Each list accepts up to 100 keywords of 1–300 characters, with surrounding whitespace removed.

Both fields are returned in public and admin article lists and detail responses, including create/update responses. They are independent of tags and JSON-LD; storing keywords does not automatically change the article's `schema` field. The dashboard should send arrays and populate its inputs from the returned fields.

Before starting the updated backend, run `alembic upgrade head`. Migration `0007_article_keywords` adds non-null array columns with empty defaults for existing articles. No keyword backfill is required.
