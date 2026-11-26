"""Persistent, versioned collection records for papers."""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

from src import runtime_config


STATUSES = frozenset({"uncollected", "in_progress", "complete", "out_of_scope"})
MAX_NOTE_LENGTH = 16_384
MAX_PACKAGE_BYTES = 16 * 1024 * 1024
_REVIEW_COUNTS = ("questionnaire_answers", "reviewed_condition_rows", "pending_condition_rows")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS collection_packages (
    sha256 TEXT PRIMARY KEY,
    payload BLOB NOT NULL,
    metadata_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_collection (
    paper_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    note TEXT NOT NULL,
    revision INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    package_sha256 TEXT REFERENCES collection_packages(sha256),
    last_mutation_sha256 TEXT NOT NULL
);
"""


class RevisionConflict(Exception):
    """The caller's revision is stale."""

    def __init__(self, current_revision: int):
        self.current_revision = current_revision
        super().__init__(f"采集记录已变更，当前修订号为 {current_revision}，请刷新后重试")


def db_path() -> Path:
    return runtime_config.user_data_root() / "literature" / "collection_state.db"


def _connect(path: Path, *, writable: bool) -> sqlite3.Connection:
    if writable:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=30)
    else:
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    connection.row_factory = sqlite3.Row
    if writable:
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.executescript(_SCHEMA)
        except Exception:
            connection.close()
            raise
    return connection


def _paper_id(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ValueError("文献ID无效")
    return value


def _expected_revision(value: int) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("expected_revision 必须是非负整数")
    return value


def _note(value: str) -> str:
    if not isinstance(value, str) or len(value) > MAX_NOTE_LENGTH:
        raise ValueError(f"采集备注必须是至多 {MAX_NOTE_LENGTH} 字的字符串")
    return value


def _normalize_doi(value: str | None) -> str:
    doi = (value or "").strip().casefold()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if doi.startswith(prefix):
            return doi.removeprefix(prefix).strip()
    return doi


def _encode_json(value: object) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("采集包含无法序列化的 JSON 值") from exc


def _prepare_package(paper_id: str, doi: str | None, package: dict) -> tuple[str, bytes, dict]:
    if not isinstance(package, dict) or type(package.get("schema_version")) is not int or package["schema_version"] != 1:
        raise ValueError("采集包 schema_version 必须为 1")
    if package.get("paper_id") != paper_id:
        raise ValueError("采集包文献ID与当前文献不一致")
    package_doi = package.get("doi")
    if not isinstance(package_doi, str) or _normalize_doi(package_doi) != _normalize_doi(doi):
        raise ValueError("采集包 DOI 与当前文献不一致")
    collected_on = package.get("collected_on")
    try:
        valid_date = isinstance(collected_on, str) and date.fromisoformat(collected_on).isoformat() == collected_on
    except ValueError:
        valid_date = False
    if not valid_date:
        raise ValueError("采集包 collected_on 必须为 YYYY-MM-DD")

    coverage = package.get("coverage")
    if not isinstance(coverage, dict) or any(
        not isinstance(key, str) or not key.strip() or type(value) is not int or value < 0
        for key, value in coverage.items()
    ):
        raise ValueError("采集包 coverage 必须是名称到非负整数的映射")
    review = package.get("review")
    if not isinstance(review, dict) or any(type(review.get(key)) is not int or review[key] < 0 for key in _REVIEW_COUNTS):
        raise ValueError("采集包 review 缺少有效的问卷及条件行计数")
    files = package.get("files")
    if not isinstance(files, dict) or not files or any(
        not isinstance(name, str) or not name.strip() or len(name) > 260 or any(ord(c) < 32 for c in name)
        for name in files
    ):
        raise ValueError("采集包 files 必须包含有效的文件名及 JSON 内容")

    payload = _encode_json(package)
    if len(payload) > MAX_PACKAGE_BYTES:
        raise ValueError(f"采集包超过 {MAX_PACKAGE_BYTES // (1024 * 1024)} MiB")
    digest = hashlib.sha256(payload).hexdigest()
    metadata = {"sha256": digest, "collected_on": collected_on,
                "coverage": coverage, "review": {key: review[key] for key in _REVIEW_COUNTS},
                "files": sorted(files)}
    return digest, payload, metadata


def _row(connection: sqlite3.Connection, paper_id: str) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT c.*, p.metadata_json FROM paper_collection c "
        "LEFT JOIN collection_packages p ON p.sha256=c.package_sha256 WHERE c.paper_id=?",
        (paper_id,),
    ).fetchone()


def _public_state(paper_id: str, row: sqlite3.Row | None) -> dict:
    if row is None:
        return {"paper_id": paper_id, "status": "uncollected", "note": "",
                "revision": 0, "updated_at": None, "package": None}
    return {"paper_id": paper_id, "status": row["status"], "note": row["note"],
            "revision": row["revision"], "updated_at": row["updated_at"],
            "package": json.loads(row["metadata_json"]) if row["metadata_json"] else None}


def _has_collection_table(connection: sqlite3.Connection) -> bool:
    # A reader can see the new SQLite file while its first writer is initializing it.
    return connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='paper_collection'"
    ).fetchone() is not None


def get_collection(paper_id: str, *, path: Path | None = None) -> dict:
    paper_id = _paper_id(paper_id)
    target = Path(path) if path is not None else db_path()
    if not target.is_file():
        return _public_state(paper_id, None)
    with closing(_connect(target, writable=False)) as connection:
        row = _row(connection, paper_id) if _has_collection_table(connection) else None
        return _public_state(paper_id, row)


def get_package(paper_id: str, *, path: Path | None = None) -> tuple[bytes, str] | None:
    """Return the canonical package bytes and SHA256 for the current revision."""
    paper_id = _paper_id(paper_id)
    target = Path(path) if path is not None else db_path()
    if not target.is_file():
        return None
    with closing(_connect(target, writable=False)) as connection:
        if not _has_collection_table(connection):
            return None
        row = connection.execute(
            "SELECT p.payload,p.sha256 FROM paper_collection c "
            "JOIN collection_packages p ON p.sha256=c.package_sha256 WHERE c.paper_id=?",
            (paper_id,),
        ).fetchone()
    if row is None:
        return None
    payload = bytes(row["payload"])
    if hashlib.sha256(payload).hexdigest() != row["sha256"]:
        raise RuntimeError("采集包完整性检查失败")
    return payload, row["sha256"]


def _mutate(paper_id: str, status: str, note: str | None, expected_revision: int,
            package: tuple[str, bytes, dict] | None, path: Path | None) -> dict:
    target = Path(path) if path is not None else db_path()
    mutation_digest = hashlib.sha256(_encode_json(
        [paper_id, status, note, expected_revision, package[0] if package else None]
    )).hexdigest()
    with closing(_connect(target, writable=True)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _row(connection, paper_id)
        state = _public_state(paper_id, row)
        if expected_revision != state["revision"]:
            if row is not None and state["revision"] == expected_revision + 1 and row["last_mutation_sha256"] == mutation_digest:
                return state
            raise RevisionConflict(state["revision"])

        new_note = state["note"] if note is None else note
        current_sha = row["package_sha256"] if row is not None else None
        new_sha = package[0] if package else current_sha
        if (status, new_note, new_sha) == (state["status"], state["note"], current_sha):
            return state
        if package:
            digest, payload, metadata = package
            connection.execute(
                "INSERT OR IGNORE INTO collection_packages(sha256,payload,metadata_json) VALUES(?,?,?)",
                (digest, payload, _encode_json(metadata).decode("utf-8")),
            )
            saved = connection.execute("SELECT payload FROM collection_packages WHERE sha256=?", (digest,)).fetchone()
            if bytes(saved["payload"]) != payload:
                raise RuntimeError("同一采集包摘要对应不同内容")
        connection.execute(
            "INSERT INTO paper_collection(paper_id,status,note,revision,updated_at,package_sha256,last_mutation_sha256) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(paper_id) DO UPDATE SET "
            "status=excluded.status,note=excluded.note,revision=excluded.revision,updated_at=excluded.updated_at,"
            "package_sha256=excluded.package_sha256,last_mutation_sha256=excluded.last_mutation_sha256",
            (paper_id, status, new_note, state["revision"] + 1,
             datetime.now(timezone.utc).isoformat(timespec="seconds"), new_sha, mutation_digest),
        )
        return _public_state(paper_id, _row(connection, paper_id))


def update_collection(paper_id: str, status: str, note: str, expected_revision: int,
                      *, path: Path | None = None) -> dict:
    if not isinstance(status, str) or status not in STATUSES:
        raise ValueError("采集状态无效")
    return _mutate(_paper_id(paper_id), status, _note(note), _expected_revision(expected_revision), None, path)


def publish_package(paper_id: str, doi: str | None, package: dict, expected_revision: int,
                    note: str | None = None, *, path: Path | None = None) -> dict:
    """Publish a package using the caller-verified library paper identity."""
    paper_id = _paper_id(paper_id)
    expected_revision = _expected_revision(expected_revision)
    note = _note(note) if note is not None else None
    prepared = _prepare_package(paper_id, doi, package)
    return _mutate(paper_id, "complete", note, expected_revision, prepared, path)
