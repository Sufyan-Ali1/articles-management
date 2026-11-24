"""Synchronous ORM hooks execute at the commit boundary, before webhook delivery."""

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from app.models import Article, ArticleType, Author, Category, Tag


@event.listens_for(Session, "before_flush")
def remember_public_changes(session: Session, flush_context: object, instances: object) -> None:
    for row in session.new | session.dirty | session.deleted:
        if isinstance(row, Article):
            state = inspect(row)
            status = state.attrs.status.history
            if row.status == "published" or "published" in status.deleted:
                session.info["public_changed"] = True
            if (
                status.has_changes()
                or state.attrs.scheduled_publish_at.history.has_changes()
                or row in session.deleted
            ):
                session.info["schedule_changed"] = True
        elif isinstance(row, (ArticleType, Author, Category, Tag)):
            session.info["public_changed"] = True


@event.listens_for(Session, "after_commit")
def public_commit(session: Session) -> None:
    if session.info.pop("public_changed", False):
        cache = session.info.get("public_cache")
        if cache is not None:
            cache.invalidate()
    if session.info.pop("schedule_changed", False):
        wake = session.info.get("scheduler_wake")
        if wake is not None:
            wake.set()


@event.listens_for(Session, "after_rollback")
def public_rollback(session: Session) -> None:
    session.info.pop("public_changed", None)
    session.info.pop("schedule_changed", None)
