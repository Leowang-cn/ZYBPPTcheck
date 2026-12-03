"""SQLAlchemy models for jobs, courseware, pages, issues, and prompts."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Float,
    Integer,
    JSON,
    String,
    Text,
    false,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class ReviewJob(Base):
    __tablename__ = "review_job"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=new_id
    )
    title: Mapped[str] = mapped_column(String(255), default="课件审核")
    prompt_text: Mapped[str] = mapped_column(Text, default="")
    prompt_template_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True
    )
    ocr_model: Mapped[str] = mapped_column(String(128), default="fake-ocr")
    review_model: Mapped[str] = mapped_column(
        String(128), default="fake-review"
    )
    status: Mapped[str] = mapped_column(
        String(16), default="queued", index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    coursewares: Mapped[list["Courseware"]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )


class Courseware(Base):
    __tablename__ = "courseware"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=new_id
    )
    job_id: Mapped[str] = mapped_column(
        ForeignKey("review_job.id"), index=True
    )
    source_type: Mapped[str] = mapped_column(String(16))
    display_name: Mapped[str] = mapped_column(String(255))
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    original_object_key: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(
        String(16), default="queued", index=True
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    render_meta: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    job: Mapped[ReviewJob] = relationship(back_populates="coursewares")
    pages: Mapped[list["Page"]] = relationship(
        back_populates="courseware", cascade="all, delete-orphan"
    )


class Page(Base):
    __tablename__ = "page"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=new_id
    )
    courseware_id: Mapped[str] = mapped_column(
        ForeignKey("courseware.id"), index=True
    )
    index: Mapped[int] = mapped_column(Integer)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    image_key: Mapped[str] = mapped_column(Text)
    annotated_image_key: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    thumb_key: Mapped[str] = mapped_column(Text)
    source_text: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    ocr_result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    review_raw: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), default="queued", index=True
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    courseware: Mapped[Courseware] = relationship(back_populates="pages")
    issues: Mapped[list["Issue"]] = relationship(
        back_populates="page", cascade="all, delete-orphan"
    )


class Issue(Base):
    __tablename__ = "issue"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=new_id
    )
    page_id: Mapped[str] = mapped_column(ForeignKey("page.id"), index=True)
    courseware_id: Mapped[str] = mapped_column(
        ForeignKey("courseware.id"), index=True
    )
    job_id: Mapped[str] = mapped_column(
        ForeignKey("review_job.id"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer)
    category: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16), default="medium")
    original_text: Mapped[str] = mapped_column(Text, default="")
    problem: Mapped[str] = mapped_column(Text, default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    suggestion: Mapped[str] = mapped_column(Text, default="")
    bbox: Mapped[list | None] = mapped_column(JSON, nullable=True)
    bbox_source: Mapped[str] = mapped_column(String(16), default="none")
    confirm_state: Mapped[str] = mapped_column(
        String(16), default="pending", index=True
    )
    reviewer_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(
        String(16), default="model", server_default="model"
    )
    sources: Mapped[list[str]] = mapped_column(
        JSON, default=list, server_default="[]"
    )
    confidence: Mapped[float] = mapped_column(
        Float, default=0.5, server_default="0.5"
    )
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    edited_by_user: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    page: Mapped[Page] = relationship(back_populates="issues")


class PromptTemplate(Base):
    __tablename__ = "prompt_template"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=new_id
    )
    name: Mapped[str] = mapped_column(String(128), unique=True)
    content: Mapped[str] = mapped_column(Text)
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
