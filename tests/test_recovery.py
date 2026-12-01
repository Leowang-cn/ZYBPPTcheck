from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.db import create_database
from backend.models import Base, ReviewJob
from backend.pipeline.worker import recover_interrupted_jobs


def test_recovery_marks_running_jobs_failed(tmp_path) -> None:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'recovery.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions() as session:
        session.add(ReviewJob(id="interrupted", title="Interrupted", status="running"))
        session.add(ReviewJob(id="queued", title="Queued", status="queued"))
        session.commit()

    assert recover_interrupted_jobs(sessions) == 1
    with sessions() as session:
        interrupted = session.get(ReviewJob, "interrupted")
        queued = session.get(ReviewJob, "queued")
        assert interrupted.status == "failed"
        assert interrupted.error == "服务重启中断"
        assert interrupted.finished_at is not None
        assert queued.status == "queued"
    engine.dispose()


def test_sqlite_database_uses_wal_mode(tmp_path) -> None:
    engine, _ = create_database(f"sqlite:///{tmp_path / 'wal.sqlite'}")
    with engine.connect() as connection:
        mode = connection.exec_driver_sql("PRAGMA journal_mode").scalar_one()
    assert mode.lower() == "wal"
    engine.dispose()
