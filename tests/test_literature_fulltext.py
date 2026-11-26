"""Offline full-text indexing, provenance, isolation and read-limit checks."""
import hashlib
from pathlib import Path
import sqlite3

import fitz
import pytest

from src.literature import fulltext
from src.assistant.tools import littext


def _pdf(path: Path, texts: list[str]) -> Path:
    doc = fitz.open()
    for text in texts:
        page = doc.new_page(width=1600, height=2200)
        if text:
            page.insert_text((36, 36), text, fontsize=8)
    doc.save(str(path))
    doc.close()
    return path


def _attachment(path, fid="pf_123456789abc", pid="1727", role="main"):
    return {"file_id": fid, "paper_id": pid, "role": role,
            "filename": path.name, "path": str(path)}


@pytest.fixture
def indexed(tmp_path, monkeypatch):
    app = tmp_path / "app"
    monkeypatch.setenv("COF_DATA_DIR", str(app))
    main = _pdf(tmp_path / "paper.pdf", ["Overview of TFPT COF chemistry.",
                                        "Continuous freestanding film using TFPT with diamine."])
    si = _pdf(tmp_path / "supplement.pdf", ["Supported film protocol. Catalyst concentration differs."])
    records = [_attachment(main), _attachment(si, "pf_abcdef123456", role="si")]
    report = fulltext.build_index(records, fulltext.index_path())
    return records, report


def test_missing_index_does_not_create_directory_or_db(tmp_path, monkeypatch):
    app = tmp_path / "missing-app"
    monkeypatch.setenv("COF_DATA_DIR", str(app))
    assert not fulltext.search_fulltext("film")["available"]
    assert not fulltext.read_pdf_pages("pf_123456789abc")["available"]
    assert not app.exists()


def test_search_has_page_role_hash_and_explicit_unreviewed_status(indexed):
    records, report = indexed
    assert (report["indexed_files"], report["indexed_pages"]) == (2, 3)
    hit = fulltext.search_fulltext("freestanding")["results"][0]
    assert hit["pdf_page"] == 2 and hit["role"] == "main"
    assert hit["source_locator"]["sha256"] == hashlib.sha256(Path(records[0]["path"]).read_bytes()).hexdigest()
    assert hit["read_args"]["page_start"] == 2
    result = fulltext.search_fulltext("film")
    assert result["training_eligible"] is False
    assert result["review_status"] == "unreviewed"
    assert "未核验" in result["notice"]


def test_filter_si_and_read_separate_condition_context(indexed):
    hits = fulltext.search_fulltext("film", paper_id="1727", role="si")["results"]
    assert len(hits) == 1 and hits[0]["file_id"] == "pf_abcdef123456"
    read = fulltext.read_pdf_pages(hits[0]["file_id"], 1, 1)
    assert read["source"]["role"] == "si"
    assert "Catalyst concentration differs" in read["pages"][0]["text"]
    assert "freestanding" not in read["pages"][0]["text"]
    assert not fulltext.search_fulltext("film", paper_id="other")["results"]


def test_library_fulltext_route_exposes_page_and_hash_without_local_path(indexed):
    from api.routers.library import library_fulltext_search

    result = library_fulltext_search(q="film", paper_id="1727", role="si", top_k=5)
    assert result["available"] is True
    hit, = result["results"]
    assert (hit["paper_id"], hit["file_id"], hit["role"], hit["pdf_page"]) == (
        "1727", "pf_abcdef123456", "si", 1,
    )
    assert hit["source_locator"]["sha256"]
    assert "path" not in hit["source_locator"]


def test_cjk_substring_fallback_and_query_cannot_execute_sql(indexed):
    # A text-layer fixture for a Chinese substring inside one FTS unicode token.
    with sqlite3.connect(fulltext.index_path()) as conn:
        conn.execute("UPDATE pages SET text='记录连续成膜实验条件' WHERE id=1")
        conn.execute("INSERT INTO pages_fts(pages_fts) VALUES('rebuild')")
    result = fulltext.search_fulltext("成膜")
    assert result["method"] == "literal_substring"
    assert len(result["results"]) == 1
    assert fulltext.search_fulltext("' OR 1=1; DROP TABLE pages --")["results"] == []
    assert fulltext.read_pdf_pages("pf_123456789abc")["found"]


def test_read_connections_are_ro_and_do_not_change_index(indexed):
    path = fulltext.index_path()
    before = (path.read_bytes(), path.stat().st_mtime_ns, set(path.parent.iterdir()))
    fulltext.search_fulltext("TFPT")
    fulltext.read_pdf_pages("pf_123456789abc", 1, 2)
    conn = fulltext._open_readonly(None)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM pages")
    finally:
        conn.close()
    assert before == (path.read_bytes(), path.stat().st_mtime_ns, set(path.parent.iterdir()))


def test_app_root_is_resolved_per_call_without_cross_library_reads(indexed, tmp_path, monkeypatch):
    original = fulltext.index_path()
    monkeypatch.setenv("COF_DATA_DIR", str(tmp_path / "other-app"))
    result = fulltext.search_fulltext("freestanding")
    assert not result["available"] and not result["results"]
    assert fulltext.search_fulltext("freestanding", db_path=original)["count"] == 1


def test_bad_empty_duplicate_and_missing_sources_reported_without_losing_good_pdf(tmp_path):
    good = _pdf(tmp_path / "good.pdf", ["Valid TFPT text"])
    empty = _pdf(tmp_path / "blank.pdf", [""])
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a valid PDF")
    report = fulltext.build_index(
        [_attachment(good), _attachment(good), _attachment(empty, "empty"),
         _attachment(bad, "bad"), _attachment(tmp_path / "absent.pdf", "missing"), {}],
        tmp_path / "fulltext.db")
    assert report["indexed_files"] == 2
    assert report["duplicates"] == ["pf_123456789abc"]
    assert len(report["errors"]) == 3
    assert report["empty_files"][0]["file_id"] == "empty"
    assert fulltext.search_fulltext("TFPT", db_path=tmp_path / "fulltext.db")["count"] == 1


def test_page_cap_and_long_page_continuation_are_lossless(tmp_path):
    body = ("TFPT protocol concentration solvent temperature repeated. " * 18 + "\n") * 20
    pdf = _pdf(tmp_path / "long.pdf", [body] + [f"Page {n} conditions" for n in range(2, 8)])
    path = tmp_path / "index.db"
    fulltext.build_index([_attachment(pdf)], path)
    read = fulltext.read_pdf_pages("pf_123456789abc", 1, 7, max_chars=100000, db_path=path)
    assert read["truncated"] and read["returned_chars"] == 6000
    assert len(read["pages"]) <= 5
    text = read["pages"][0]["text"]
    while read["next_read"] and read["next_read"]["page_start"] == 1:
        read = fulltext.read_pdf_pages(**read["next_read"], db_path=path)
        text += read["pages"][0]["text"]
    with fitz.open(pdf) as doc:
        assert text == doc[0].get_text().strip()
    capped = fulltext.read_pdf_pages("pf_123456789abc", 2, 7, db_path=path)
    assert [p["pdf_page"] for p in capped["pages"]] == [2, 3, 4, 5, 6]
    assert capped["next_read"]["page_start"] == 7


def test_invalid_ranges_and_unknown_attachment_are_explicit(indexed):
    assert not fulltext.read_pdf_pages("unknown")["found"]
    assert fulltext.read_pdf_pages("pf_123456789abc", 999)["pages"] == []
    for args in ({"page_start": 0}, {"page_start": 2, "page_end": 1}, {"char_offset": -1}):
        with pytest.raises(ValueError):
            fulltext.read_pdf_pages("pf_123456789abc", **args)


def test_atomic_publication_failure_preserves_previous_index(indexed, monkeypatch):
    records, _ = indexed
    output = fulltext.index_path()
    before = output.read_bytes()
    def unavailable(*_):
        raise PermissionError("index held by another reader")
    monkeypatch.setattr(fulltext.os, "replace", unavailable)
    with pytest.raises(PermissionError):
        fulltext.build_index(records, output)
    assert output.read_bytes() == before
    assert not list(output.parent.glob(".fulltext.db.*.tmp"))


def test_build_rejects_output_aliasing_any_original_pdf_before_writing(tmp_path):
    original = _pdf(tmp_path / "original.pdf", ["Original must survive"])
    before = original.read_bytes()
    with pytest.raises(ValueError, match="覆盖任何原始PDF"):
        fulltext.build_index([_attachment(original)], original)
    assert original.read_bytes() == before
    assert set(tmp_path.iterdir()) == {original}


def test_conflicting_file_id_is_reported_instead_of_merged(tmp_path):
    original = _pdf(tmp_path / "paper.pdf", ["TFPT experiment"])
    report = fulltext.build_index([_attachment(original), _attachment(original, pid="different")],
                                  tmp_path / "index.db")
    assert report["indexed_files"] == 1
    assert "冲突" in report["errors"][0]["error"]
    assert not fulltext.search_fulltext("TFPT", paper_id="different", db_path=tmp_path / "index.db")["results"]


def test_tool_wrappers_and_registry_are_readonly_and_expose_continuation(indexed):
    from src.assistant import registry
    for name in ("search_literature_fulltext", "read_literature_pdf_pages"):
        assert registry.confirm_impact(name, {}) is None
        assert registry.TOOLS[name]["schema"]["function"]["name"] == name
    search = registry.execute("search_literature_fulltext", {"query": "freestanding"})
    assert not search["is_error"] and "PDF第2页" in search["text"]
    read = registry.execute("read_literature_pdf_pages", {
        "file_id": "pf_123456789abc", "page_start": 2, "max_chars": 12})
    assert not read["is_error"] and read["details"]["truncated"]
    assert "已按页数/字数上限截断" in read["text"]
    assert littext.read_literature_pdf_pages({"file_id": "pf_123456789abc", "page_start": 0})["is_error"]
