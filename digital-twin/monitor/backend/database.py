from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import declarative_base, sessionmaker

BACKEND_DIR = Path(__file__).resolve().parent
# Absolute path so the database is the same file whatever directory uvicorn starts in.
DATABASE_URL = f"sqlite:///{(BACKEND_DIR / 'yacht_monitoring.db').as_posix()}"

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

# Columns added in v2. Existing semester-1 rows keep working; new columns start NULL.
V2_ALERT_COLUMNS = {
    "source": "VARCHAR(20)",
    "zone": "VARCHAR(40)",
    "video_filename": "VARCHAR(255)",
    "start_s": "FLOAT",
    "end_s": "FLOAT",
    "frame_index": "INTEGER",
    "bbox": "TEXT",
    "evidence_url": "VARCHAR(255)",
    "llm_status": "VARCHAR(20)",
    "llm_provider": "VARCHAR(40)",
    "llm_model": "VARCHAR(80)",
    "llm_verdict": "VARCHAR(40)",
    "llm_latency_ms": "FLOAT",
}


def ensure_schema():
    """Create tables, then add any v2 columns missing from an older database file."""
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        existing = {row[1] for row in conn.execute(text("PRAGMA table_info(alerts)"))}
        for column, sql_type in V2_ALERT_COLUMNS.items():
            if column not in existing:
                conn.execute(text(f"ALTER TABLE alerts ADD COLUMN {column} {sql_type}"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
