"""v2.2.0.2「助手把一次讨论一键落成实验记录」（L1 全流程联动）测试。

需求原话：「把聊出来的结论落成一条真正的实验记录（可开工、留痕、有关联）」。

本文件守的边界：
① 新关联字段（source / literature_refs / dft_job_ids / favorite_refs /
   prediction_ref）经 store 落盘后能原样读回（create_record → 文件 → get_record
   → list_records）；
② 新建记录初始状态符合「进行中不记结果」新规则：progress=running、outcome=""
   （助手工具路径同样如此，即使调用方传了 outcome）；
③ 旧记录（完全没有新字段）读取不炸、详情 / Word 导出照常，既有字段语义不变；
④ registry.execute("draft_experiment_record", ...) 端到端能建记录，返回
   details.record_id 与关联信息（前端据此跳转），中文摘要带记录编号与关联；
⑤ 重复内容检测仍生效（同收藏 + 同 notes 不重复建；新增关联并入既有草稿）；
⑥ 关联指向不存在的文献条目 / DFT 任务 / 收藏卡时：**不报错但不留假引用**
   —— 丢弃并在 text / details["dropped_refs"] 里如实列出。DOI 例外：它是对外
   可解析的文献标识（https://doi.org/…），只做格式校验（合法即保留），本地
   文献库命中时回填 paper_id / 标题（不联网核验，见 tools/records.py 注释）。

数据隔离：记录 / 收藏 / 知识库 / 文献库（titles）/ DFT 任务注册表全部
monkeypatch 到 pytest tmp_path（--basetemp 落在仓库 .tmp_xtb/ 内），并有专门
用例核对真实记录目录文件集在本文件跑动前后不变。

命名空间说明：本仓库同时存在 src.* 与裸包两套模块实例（API 路由用裸包、
助手工具用 src.*），因此两套都打桩到同一临时目录 —— 与
tests/test_assistant_v2_tools.py 的既有做法一致。
"""

from __future__ import annotations

import importlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(PROJECT_ROOT), str(PROJECT_ROOT / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import favorites.store as fav_store_bare  # noqa: E402
import records.store as rec_store_bare  # noqa: E402
import src.favorites.store as fav_store_pkg  # noqa: E402
import src.records.store as rec_store_pkg  # noqa: E402
from api.main import app  # noqa: E402
from src.assistant import registry  # noqa: E402
from src.assistant.tools import records as records_tool  # noqa: E402

client = TestClient(app)

TP = "O=CC1=C(C=O)C(=O)C(C=O)=C1O"   # 均苯三甲醛类醛单体
PA = "Nc1ccc(N)cc1"                   # 对苯二胺
DOI = "10.1021/jacs.1c00001"
PAPER_ID = "1"
PAPER_TITLE = "COF 薄膜研究"
JOB_ID = "job_v2201abc"

RUNNING, FINISHED, XRD_DONE = rec_store_pkg.PROGRESS_VALUES
EMPTY = rec_store_pkg.EMPTY_OUTCOME
DEFAULT_PROGRESS = rec_store_pkg.DEFAULT_PROGRESS

# 打桩前的真实记录目录（本文件跑动前后必须一致 —— 不碰真实用户数据）
_REAL_RECORDS_DIR = rec_store_bare.RECORDS_DIR
_REAL_RECORDS_BEFORE = (
    sorted(p.name for p in _REAL_RECORDS_DIR.glob("rec_*.json"))
    if _REAL_RECORDS_DIR.is_dir() else []
)


def _import_optional(name: str):
    try:
        return importlib.import_module(name)
    except ImportError:  # pragma: no cover - 依赖缺失时跳过对应打桩
        return None


# 两套命名空间下的文献 / DFT 模块（助手的 _modules() 会按 src.* 优先解析）
_KNOWLEDGE_MODS = [m for m in (
    _import_optional("src.literature.knowledge"),
    _import_optional("literature.knowledge")) if m is not None]
_RESOLVER_MODS = [m for m in (
    _import_optional("src.literature.resolver"),
    _import_optional("literature.resolver")) if m is not None]
_DFT_JOB_MODS = [m for m in (
    _import_optional("src.dft.jobs"),
    _import_optional("dft.jobs")) if m is not None]


@pytest.fixture
def env(tmp_path, monkeypatch):
    """记录 / 收藏 / 知识库 / 文献库 / DFT 任务全部隔离到 tmp_path。"""
    rec_d = tmp_path / "records"
    att_d = tmp_path / "attachments"
    fav_d = tmp_path / "favorites"
    ke_path = tmp_path / "knowledge_entries.jsonl"
    titles_path = tmp_path / "titles.json"

    # 记录 / 收藏：两套命名空间都指向同一临时目录（文件级共享）
    for mod in (rec_store_bare, rec_store_pkg):
        monkeypatch.setattr(mod, "RECORDS_DIR", rec_d)
        monkeypatch.setattr(mod, "ATTACHMENTS_DIR", att_d)
    for mod in (fav_store_bare, fav_store_pkg):
        monkeypatch.setattr(mod, "FAVORITES_DIR", fav_d)
    # 知识库条目库 + 文献库（titles）：打桩到临时文件
    for mod in _KNOWLEDGE_MODS:
        monkeypatch.setattr(mod, "ENTRIES_PATH", ke_path)
    titles_seen = []
    for res_mod in _RESOLVER_MODS:
        titles_mod = getattr(res_mod, "titles", None)
        if titles_mod is None or any(titles_mod is t for t in titles_seen):
            continue
        titles_seen.append(titles_mod)
        monkeypatch.setattr(titles_mod, "TITLES_PATH", titles_path)
        if hasattr(titles_mod, "reload"):
            titles_mod.reload()
    titles_path.write_text(json.dumps(
        {PAPER_ID: {"title": PAPER_TITLE, "doi": DOI}}, ensure_ascii=False),
        encoding="utf-8")
    for titles_mod in titles_seen:
        if hasattr(titles_mod, "reload"):
            titles_mod.reload()

    # DFT 任务注册表：清空后注入一个「真实存在」的任务，测试结束恢复原状
    dft_saved = [(mod, dict(mod._JOBS)) for mod in _DFT_JOB_MODS]
    for mod in _DFT_JOB_MODS:
        with mod._LOCK:
            mod._JOBS.clear()
            mod._JOBS[JOB_ID] = {"job_id": JOB_ID, "status": "done",
                                 "created_at": "2026-10-12T10:00:00Z"}
    try:
        yield SimpleNamespace(records_dir=rec_d, attachments_dir=att_d,
                              favorites_dir=fav_d, ke_path=ke_path,
                              titles_path=titles_path)
    finally:
        for mod, snapshot in dft_saved:
            with mod._LOCK:
                mod._JOBS.clear()
                mod._JOBS.update(snapshot)
        for titles_mod in titles_seen:
            if hasattr(titles_mod, "reload"):
                titles_mod.reload()


def _new_favorite() -> str:
    """建一张收藏卡（单体组），返回 id。"""
    return fav_store_pkg.add_favorite(TP, PA)["id"]


def _new_knowledge_entry() -> str:
    """建一条知识库条目（真实走 knowledge.add_entries 校验），返回 entry_id。"""
    assert _KNOWLEDGE_MODS, "文献知识库模块不可用"
    entries = _KNOWLEDGE_MODS[0].add_entries(PAPER_ID, [{
        "kind": "film_outcome", "group_id": "G1",
        "ald_smiles": TP, "amine_smiles": PA, "film_label": 1,
        "evidence": "原文依据", "experiment": "S1",
    }])
    return entries[0]["entry_id"]


def _on_disk(rec_d: Path, rec_id: str) -> dict:
    return json.loads((rec_d / f"{rec_id}.json").read_text(encoding="utf-8"))


def _docx_text(content: bytes) -> str:
    """python-docx 读回全文（段落 + 表格 + 页脚），与 test_records_export 同口径。"""
    import docx

    doc = docx.Document(io.BytesIO(content))
    parts = [p.text for p in doc.paragraphs]
    for t in doc.tables:
        for row in t.rows:
            for c in row.cells:
                parts.append(c.text)
    for s in doc.sections:
        parts.extend(p.text for p in s.footer.paragraphs)
    return "\n".join(parts)


def _link_kwargs(fav_id: str, ke_id: str, extra_fav: str | None = None) -> dict:
    return {
        "source": "助手讨论 2026-10-12",
        "literature_refs": [ke_id],
        "dft_job_ids": [JOB_ID],
        "favorite_refs": [fav_id] + ([extra_fav] if extra_fav else []),
        "prediction_ref": {"history_id": "hist_1", "score": 0.78,
                           "ood": "none"},
    }


# ---------------------------------------------------------------------------
# ① 新字段落盘与读回
# ---------------------------------------------------------------------------

class TestStoreLinkFields:
    def test_create_persists_and_reads_back(self, env):
        """五个关联字段落盘 → get_record / list_records 原样读回。"""
        fav_id = _new_favorite()
        extra_fav = fav_store_pkg.add_favorite("O=Cc1ccccc1", "Nc1ccccc1")["id"]
        ke_id = _new_knowledge_entry()
        rec = rec_store_pkg.create_record(
            favorite_id=fav_id, experiment_no="L1", status="draft",
            notes="讨论结论",
            **_link_kwargs(fav_id, ke_id, extra_fav=extra_fav))
        rid = rec["record_id"]

        disk = _on_disk(env.records_dir, rid)
        assert disk["source"] == "助手讨论 2026-10-12"
        assert disk["dft_job_ids"] == [JOB_ID]
        # 主关联 favorite_id 不重复收进 favorite_refs（额外收藏卡照收）
        assert disk["favorite_refs"] == [extra_fav]
        assert disk["prediction_ref"] == {"history_id": "hist_1",
                                          "score": 0.78, "ood": "none"}
        assert disk["literature_refs"] == [{
            "entry_id": ke_id, "doi": "", "paper_id": "", "label": ""}]

        read = rec_store_pkg.get_record(rid)
        for key in ("source", "literature_refs", "dft_job_ids",
                    "favorite_refs", "prediction_ref"):
            assert read[key] == disk[key], key
        # 既有字段语义不动
        assert read["conditions"]["solvent_1"] == ""
        assert read["favorite_id"] == fav_id
        assert read["status"] == "draft"
        assert rec_store_pkg.list_records()[0]["literature_refs"] == \
            disk["literature_refs"]

    def test_update_overwrites_only_when_given(self, env):
        """update 只在显式传入时覆盖关联字段（缺字段保持原值）。"""
        fav_id = _new_favorite()
        rec = rec_store_pkg.create_record(
            favorite_id=fav_id, status="draft", source="助手讨论",
            dft_job_ids=[JOB_ID], notes="n")
        rid = rec["record_id"]
        # 无关写入（只改备注）不动关联
        rec_store_pkg.update_record(rid, {"notes": "改过的备注"})
        assert rec_store_pkg.get_record(rid)["dft_job_ids"] == [JOB_ID]
        assert rec_store_pkg.get_record(rid)["source"] == "助手讨论"
        # 显式传入才覆盖；传 None 视为清空
        rec_store_pkg.update_record(rid, {"dft_job_ids": ["job_other"]})
        assert rec_store_pkg.get_record(rid)["dft_job_ids"] == ["job_other"]
        rec_store_pkg.update_record(rid, {"prediction_ref": None})
        assert rec_store_pkg.get_record(rid)["prediction_ref"] is None

    def test_normalizers_are_loose_not_crashing(self, env):
        """归一器对乱值一律给安全默认（旧数据/手改 JSON 不炸）。"""
        assert rec_store_pkg._normalize_literature_refs(None) == []
        assert rec_store_pkg._normalize_literature_refs(123) == []
        assert rec_store_pkg._normalize_str_list(5) == ["5"]
        assert rec_store_pkg._normalize_str_list("a, b；c") == ["a", "b", "c"]
        assert rec_store_pkg._normalize_prediction_ref("") is None
        assert rec_store_pkg._normalize_prediction_ref(0.66) == {
            "history_id": "", "score": 0.66, "ood": ""}
        # DOI / entry id 的格式口径
        assert rec_store_pkg.is_valid_doi("https://doi.org/10.1021/x.1")
        assert not rec_store_pkg.is_valid_doi("jacs.1c00001")
        assert rec_store_pkg.normalize_doi("https://doi.org/10.1021/x.1") == \
            "10.1021/x.1"


# ---------------------------------------------------------------------------
# ② 初始状态：progress=running 且 outcome=""
# ---------------------------------------------------------------------------

class TestInitialStateRunning:
    def test_store_default_is_running_with_empty_outcome(self, env):
        fav_id = _new_favorite()
        rec = rec_store_pkg.create_record(favorite_id=fav_id, status="draft")
        assert rec["progress"] == RUNNING
        assert rec["outcome"] == EMPTY
        disk = _on_disk(env.records_dir, rec["record_id"])
        assert disk["progress"] == RUNNING and disk["outcome"] == EMPTY

    def test_store_running_stated_drops_outcome(self, env):
        """progress 表态为 running 时 outcome 被归一为空串（v2.2.0.1 规则不变）。"""
        rec = rec_store_pkg.create_record(
            favorite_id=_new_favorite(), status="draft", experiment_no="R1",
            outcome="film", progress=RUNNING)
        assert rec["outcome"] == EMPTY
        assert _on_disk(env.records_dir, rec["record_id"])["outcome"] == EMPTY

    def test_tool_record_starts_running_with_empty_outcome(self, env):
        """助手工具建记录：progress=running、outcome=""（即使传了 outcome）。"""
        r = records_tool.draft_experiment_record({
            "favorite_id": _new_favorite(), "notes": "投料",
            "outcome": "film", "experiment_no": "A5"})
        assert r["is_error"] is False
        rec = rec_store_pkg.get_record(r["details"]["record_id"])
        assert rec["progress"] == RUNNING and rec["outcome"] == EMPTY
        assert r["details"]["progress"] == RUNNING
        assert r["details"]["outcome"] == EMPTY
        assert "不记结果" in r["text"] and "未写入" in r["text"]
        # 草稿宽松路径照旧：没有结果也能存
        assert rec["status"] == "draft"


# ---------------------------------------------------------------------------
# ③ 旧记录（无新字段）兼容：读取 / 详情 / 导出
# ---------------------------------------------------------------------------

def _write_legacy_record(rec_d: Path) -> str:
    """手写一条「v2.2.0.2 之前」的记录（完全没有新关联字段）。"""
    rec_d.mkdir(parents=True, exist_ok=True)
    rid = "rec_20260101_001"
    (rec_d / f"{rid}.json").write_text(json.dumps({
        "schema_version": "1.0", "record_type": "experiment_record",
        "record_id": rid, "experiment_no": "A1", "favorite_id": None,
        "aldehyde": {"smiles": "O=Cc1ccccc1", "cas": "100-52-7",
                     "name": "苯甲醛"},
        "amine": {"smiles": "Nc1ccccc1", "cas": "62-53-3", "name": "苯胺"},
        "conditions": {"solvent_1": "甲苯"}, "outcome": "film",
        "strength": "可成片", "notes": "实验编号：A1", "operator": "张三",
        "date": "2026-01-01",
    }, ensure_ascii=False), encoding="utf-8")
    return rid


class TestLegacyRecordCompat:
    def test_missing_fields_default_and_old_values_kept(self, env):
        rid = _write_legacy_record(env.records_dir)
        rec = rec_store_pkg.get_record(rid)
        assert rec["source"] == "" and rec["literature_refs"] == []
        assert rec["dft_job_ids"] == [] and rec["favorite_refs"] == []
        assert rec["prediction_ref"] is None
        # 既有字段语义一律不动
        assert rec["outcome"] == "film"
        assert rec["experiment_no"] == "A1"
        assert rec["conditions"]["solvent_1"] == "甲苯"
        assert rec["progress"] == DEFAULT_PROGRESS
        assert [r["record_id"] for r in rec_store_pkg.list_records()] == [rid]
        assert rec_store_pkg.list_records(favorite_id=None)[0]["record_id"] == rid

    def test_garbage_field_values_do_not_raise(self, env):
        """新字段被写坏（类型不对 / 结构混乱）时读取照样不炸。"""
        rid = _write_legacy_record(env.records_dir)
        path = env.records_dir / f"{rid}.json"
        obj = json.loads(path.read_text(encoding="utf-8"))
        obj.update({"source": None, "literature_refs": "bogus",
                    "dft_job_ids": {"job_id": "j1"}, "favorite_refs": 7,
                    "prediction_ref": {"note": "没有分数"}})
        path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        rec = rec_store_pkg.get_record(rid)
        assert rec["source"] == ""
        assert rec["literature_refs"] == [
            {"entry_id": "", "doi": "", "paper_id": "", "label": "bogus"}]
        assert rec["dft_job_ids"] == ["j1"]
        assert rec["favorite_refs"] == ["7"]
        assert rec["prediction_ref"] is None

    def test_api_detail_and_export_still_work(self, env, monkeypatch):
        """旧记录：GET 详情与 Word 导出都正常（导出不联网：性质卡走降级路径）。"""
        import recommend.monomer_props as monomer_props

        def _no_llm(smiles, name=""):
            raise RuntimeError("LLM 未配置")

        monkeypatch.setattr(monomer_props, "get_monomer_properties", _no_llm)
        rid = _write_legacy_record(env.records_dir)

        detail = client.get(f"/api/records/{rid}")
        assert detail.status_code == 200
        body = detail.json()
        assert body["outcome"] == "film"
        assert body["literature_refs"] == [] and body["prediction_ref"] is None

        resp = client.get(f"/api/records/{rid}/export")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith(
            "application/vnd.openxmlformats-officedocument")
        assert resp.content[:2] == b"PK"
        text = _docx_text(resp.content)
        for kw in ("实验记录", rid, "A1", "苯甲醛", "甲苯", "未配置 LLM"):
            assert kw in text, f"导出文档缺少关键内容: {kw}"

    def test_new_record_export_unaffected_by_link_fields(self, env, monkeypatch):
        """带关联的新记录导出同样正常（新字段不进导出正文，不改变既有版式）。"""
        import recommend.monomer_props as monomer_props
        monkeypatch.setattr(
            monomer_props, "get_monomer_properties",
            lambda smiles, name="": {"facts": {"mw": 106.12},
                                     "narrative": "该单体溶解性良好。",
                                     "narrative_source": "llm"})
        fav_id = _new_favorite()
        rec = rec_store_pkg.create_record(
            favorite_id=fav_id, experiment_no="L2", status="final",
            progress=FINISHED, outcome="film",
            **_link_kwargs(fav_id, _new_knowledge_entry()))
        resp = client.get(f"/api/records/{rec['record_id']}/export")
        assert resp.status_code == 200
        assert resp.content[:2] == b"PK"
        text = _docx_text(resp.content)
        assert rec["record_id"] in text and "该单体溶解性良好。" in text


# ---------------------------------------------------------------------------
# ④ registry 端到端：建记录 + 返回 record_id 与关联
# ---------------------------------------------------------------------------

class TestRegistryEndToEnd:
    def test_execute_creates_record_with_links(self, env):
        fav_id = _new_favorite()
        fav2 = fav_store_pkg.add_favorite("O=Cc1ccccc1", "Nc1ccccc1")["id"]
        ke_id = _new_knowledge_entry()
        args = {
            "favorite_id": fav_id,
            "notes": "讨论结论：60 ℃ 甲苯体系",
            "experiment_no": "L3",
            "operator": "ckx",
            "conditions": {"solvent_1": "甲苯", "temperature_c": "60",
                           "amount_mg": "50"},
            "source": "助手讨论 2026-10-12",
            "literature_refs": [ke_id, DOI],
            "dft_job_ids": [JOB_ID],
            "favorite_ids": [fav2],
            "prediction_score": 0.78,
            "prediction_history_id": "hist_1",
        }
        res = registry.execute("draft_experiment_record", args)
        assert res["is_error"] is False
        rid = res["details"]["record_id"]
        assert rid.startswith("rec_")

        rec = rec_store_pkg.get_record(rid)
        # 关联：entry 与同一篇文献的 DOI 合并为一条（不重复），并回填 paper_id/标题
        assert len(rec["literature_refs"]) == 1
        ref = rec["literature_refs"][0]
        assert ref["entry_id"] == ke_id and ref["doi"] == DOI
        assert ref["paper_id"] == PAPER_ID and PAPER_TITLE in ref["label"]
        assert rec["dft_job_ids"] == [JOB_ID]
        assert rec["favorite_refs"] == [fav2]
        assert rec["prediction_ref"] == {"history_id": "hist_1", "score": 0.78,
                                         "ood": ""}
        assert rec["source"] == "助手讨论 2026-10-12"
        assert rec["conditions"]["temperature_c"] == "60"
        # 非标准条件键（用量等）沿用既有「额外字段原样保留」口径，不另造结构
        assert rec["conditions"]["amount_mg"] == "50"
        assert rec["status"] == "draft" and rec["progress"] == RUNNING
        # 中文摘要带编号与关键关联（助手回复里可直接引用）
        assert rid in res["text"]
        assert "文献 1 条" in res["text"] and JOB_ID in res["text"]
        assert fav2 in res["text"] and "0.780" in res["text"]
        # details 供前端跳转
        assert res["details"]["record_id"] == rid
        assert res["details"]["literature_refs"][0]["paper_id"] == PAPER_ID
        assert res["details"]["dft_job_ids"] == [JOB_ID]
        assert res["details"]["prediction_ref"]["score"] == 0.78
        assert res["details"]["dropped_refs"] == []

        # 前端拿到的是同一份 JSON（api/routers/records.py 无 response_model，
        # 关联字段直通详情与列表接口 —— chip 渲染的数据通路）
        api_detail = client.get(f"/api/records/{rid}").json()
        assert api_detail["dft_job_ids"] == [JOB_ID]
        assert api_detail["literature_refs"][0]["doi"] == DOI
        assert api_detail["favorite_refs"] == [fav2]
        assert api_detail["prediction_ref"]["score"] == 0.78
        assert api_detail["source"] == "助手讨论 2026-10-12"
        api_list = client.get("/api/records").json()["records"]
        assert [r["record_id"] for r in api_list] == [rid]
        assert api_list[0]["literature_refs"][0]["entry_id"] == ke_id

    def test_legacy_args_still_work(self, env):
        """老调用（只给 favorite_id/notes/outcome）照样可用，新字段落默认值。"""
        res = registry.execute("draft_experiment_record", {
            "favorite_id": _new_favorite(), "notes": "老写法",
            "outcome": "partial"})
        assert res["is_error"] is False
        rec = rec_store_pkg.get_record(res["details"]["record_id"])
        assert rec["literature_refs"] == [] and rec["dft_job_ids"] == []
        assert rec["prediction_ref"] is None and rec["source"] == ""

    def test_free_record_and_param_errors_unchanged(self, env):
        res = registry.execute("draft_experiment_record", {
            "aldehyde_smiles": TP, "amine_smiles": PA, "notes": "游离草稿"})
        assert res["is_error"] is False
        rec = rec_store_pkg.get_record(res["details"]["record_id"])
        assert rec["favorite_id"] is None and rec["status"] == "draft"

        bad = registry.execute("draft_experiment_record", {"notes": "什么都没给"})
        assert bad["is_error"] is True and "参数缺失" in bad["text"]
        bad2 = registry.execute("draft_experiment_record", {
            "aldehyde_smiles": TP, "amine_smiles": PA, "outcome": "exploded"})
        assert bad2["is_error"] is True and "outcome" in bad2["text"]

    def test_summary_text_shape(self, env):
        """中文摘要格式固定：记录编号 + 各类关联 + 来源（助手可直接引用）。"""
        import re

        fav_id = _new_favorite()
        extra = fav_store_pkg.add_favorite("O=Cc1ccccc1", "Nc1ccccc1")["id"]
        res = registry.execute("draft_experiment_record", {
            "favorite_id": fav_id, "notes": "摘要格式",
            "source": "助手讨论 2026-10-12",
            "literature_refs": [_new_knowledge_entry()],
            "dft_job_ids": [JOB_ID], "favorite_ids": [extra],
            "prediction_ref": {"history_id": "hist_1", "score": 0.78}})
        assert res["is_error"] is False
        assert re.fullmatch(
            r"已起草实验记录草稿 rec_\d{8}_\d{3}（醛 .+ / 胺 .+，状态：草稿，"
            r"实验进展：实验进行中）。关联：文献 1 条（.+）；"
            r"DFT 任务 1 个（job_v2201abc）；收藏卡 1 个（fav_\d{8}_\d{3}）；"
            r"打分引用（成膜概率 0\.780，历史 hist_1）；来源：助手讨论 2026-10-12。"
            r"可到「实验记录」页补充细节并转正；草稿不会进入正式统计。",
            res["text"],
        ), res["text"]

    def test_confirm_impact_mentions_links(self, env):
        """二次确认照旧可用，并把本次要写入的关联说清楚。"""
        impact = registry.confirm_impact("draft_experiment_record", {
            "favorite_id": "fav_x", "literature_refs": [DOI],
            "dft_job_ids": [JOB_ID], "favorite_ids": ["fav_y"],
            "prediction_score": 0.5})
        assert impact and "草稿状态保存" in impact
        assert "文献 1 条" in impact and "DFT 任务 1 个" in impact
        assert "收藏卡 1 个" in impact and "打分引用 1 条" in impact
        assert "进行中" in impact
        # 纯读工具仍无需确认
        assert registry.confirm_impact("read_experiment_records", {}) is None


# ---------------------------------------------------------------------------
# ⑤ 重复内容检测仍生效
# ---------------------------------------------------------------------------

class TestDuplicateDetection:
    def test_same_favorite_same_notes_not_duplicated(self, env):
        fav_id = _new_favorite()
        args = {"favorite_id": fav_id, "notes": "60 ℃ 预聚 2h 后浑浊",
                "operator": "ckx"}
        first = records_tool.draft_experiment_record(args)
        rid = first["details"]["record_id"]
        again = records_tool.draft_experiment_record(args)
        assert again["is_error"] is False
        assert again["details"]["record_id"] == rid
        assert again["details"]["deduplicated"] is True
        assert again["details"]["merged_links"] is False
        assert len(rec_store_pkg.list_records()) == 1

    def test_new_links_merged_into_existing_draft(self, env):
        """同内容草稿不重复建，但本次新增的关联并入既有草稿（讨论不丢关联）。"""
        fav_id = _new_favorite()
        ke_id = _new_knowledge_entry()
        args = {"favorite_id": fav_id, "notes": "同一段讨论"}
        rid = records_tool.draft_experiment_record(args)["details"]["record_id"]
        again = records_tool.draft_experiment_record({
            **args, "source": "助手讨论", "literature_refs": [ke_id],
            "dft_job_ids": [JOB_ID], "prediction_score": 0.9})
        assert again["details"]["record_id"] == rid
        assert again["details"]["merged_links"] is True
        assert len(rec_store_pkg.list_records()) == 1
        rec = rec_store_pkg.get_record(rid)
        assert rec["literature_refs"][0]["entry_id"] == ke_id
        assert rec["dft_job_ids"] == [JOB_ID]
        assert rec["prediction_ref"]["score"] == 0.9
        assert rec["source"] == "助手讨论"
        # 再重复一次：无新增 → 不写、无副作用
        third = records_tool.draft_experiment_record({
            **args, "source": "助手讨论", "literature_refs": [ke_id],
            "dft_job_ids": [JOB_ID], "prediction_score": 0.9})
        assert third["details"]["merged_links"] is False

    def test_free_record_duplicate_by_monomer_pair(self, env):
        args = {"aldehyde_smiles": TP, "amine_smiles": PA, "notes": "游离重复"}
        rid = records_tool.draft_experiment_record(args)["details"]["record_id"]
        again = records_tool.draft_experiment_record(args)
        assert again["details"]["record_id"] == rid
        assert len(rec_store_pkg.list_records()) == 1


# ---------------------------------------------------------------------------
# ⑥ 悬空关联：不报错、不留假引用（丢弃 + 如实回报）
# ---------------------------------------------------------------------------

DANGLING_KE = "ke_ffffffffffff"
DANGLING_JOB = "job_does_not_exist"
DANGLING_FAV = "fav_20990101_001"


class TestDanglingRefs:
    def test_unknown_refs_dropped_without_error(self, env):
        fav_id = _new_favorite()
        res = registry.execute("draft_experiment_record", {
            "favorite_id": fav_id, "notes": "引用了不存在的东西",
            "literature_refs": [DANGLING_KE],
            "dft_job_ids": [DANGLING_JOB, JOB_ID],
            "favorite_ids": [DANGLING_FAV],
            "prediction_score": 0.4})
        assert res["is_error"] is False
        rec = rec_store_pkg.get_record(res["details"]["record_id"])
        assert rec["literature_refs"] == []          # 不留假条目
        assert rec["dft_job_ids"] == [JOB_ID]        # 真实任务留下，假的不留
        assert rec["favorite_refs"] == []
        assert rec["prediction_ref"] == {"history_id": "", "score": 0.4,
                                         "ood": ""}
        dropped = res["details"]["dropped_refs"]
        joined = "；".join(dropped)
        assert DANGLING_KE in joined and DANGLING_JOB in joined
        assert DANGLING_FAV in joined
        assert "已丢弃 3 条" in res["text"]
        # 记录能正常读回（前端渲染时字段为空 ⇒ 整块不显示）
        assert rec_store_pkg.get_record(rec["record_id"])["dft_job_ids"] == [JOB_ID]

    def test_valid_doi_kept_even_if_not_in_library(self, env):
        """DOI 不联网核验：格式合法即保留（本地命中才回填 paper_id/标题）。"""
        res = registry.execute("draft_experiment_record", {
            "favorite_id": _new_favorite(), "notes": "外部文献",
            "literature_refs": ["10.9999/not-in-library.42", DOI]})
        assert res["is_error"] is False
        refs = rec_store_pkg.get_record(res["details"]["record_id"])[
            "literature_refs"]
        assert [r["doi"] for r in refs] == ["10.9999/not-in-library.42", DOI]
        assert refs[0]["paper_id"] == "" and refs[0]["label"].startswith("10.9999/")
        assert refs[1]["paper_id"] == PAPER_ID and PAPER_TITLE in refs[1]["label"]
        assert res["details"]["dropped_refs"] == []

    def test_non_id_strings_are_labels_not_fake_ids(self, env):
        """既不是 entry id 也不是 DOI 的字符串：只当标签保存，不当假 id。"""
        res = registry.execute("draft_experiment_record", {
            "favorite_id": _new_favorite(), "notes": "标题写法",
            "literature_refs": ["COF membranes by interfacial synthesis"]})
        assert res["is_error"] is False
        ref = rec_store_pkg.get_record(res["details"]["record_id"])[
            "literature_refs"][0]
        assert ref["entry_id"] == "" and ref["doi"] == ""
        assert ref["label"] == "COF membranes by interfacial synthesis"


# ---------------------------------------------------------------------------
# 真实数据隔离自检（跑完本文件不该在真实记录目录留下任何文件）
# ---------------------------------------------------------------------------

def test_real_records_dir_not_touched():
    now = (sorted(p.name for p in _REAL_RECORDS_DIR.glob("rec_*.json"))
           if _REAL_RECORDS_DIR.is_dir() else [])
    assert now == _REAL_RECORDS_BEFORE, (
        f"真实记录目录 {_REAL_RECORDS_DIR} 被测试写入："
        f"{sorted(set(now) - set(_REAL_RECORDS_BEFORE))}")
