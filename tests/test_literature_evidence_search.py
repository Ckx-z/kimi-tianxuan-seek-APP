"""Experimental event isolation and evidence-review boundaries."""
from copy import deepcopy
import json

import pytest

from src.literature import evidence_search as es


def entry(eid, event="run-1", **changes):
    return {"entry_id": eid, "paper_id": "42", "group_id": "G1",
            "experiment_event_id": event, "kind": "condition",
            "claim_type": "reported_fact", "review_status": "human_verified",
            "field_review_status": {"conditions": "human_verified"},
            "evidence": "TFPT synthesis full source passage",
            "conditions": {"temperature_c": "100"},
            "source_locator": {"pdf_page": 7, "file_id": "SI1"}, **changes}


@pytest.fixture
def rows(monkeypatch):
    data = [entry("ke_a"),
            entry("ke_b", kind="film_outcome", film_label=1,
                  outcome_state="success", film_type="freestanding"),
            entry("ke_c", event="run-2", conditions={"temperature_c": "120"},
                  outcome_state="failed")]
    monkeypatch.setattr(es, "_load_entries", lambda: deepcopy(data))
    return data


def test_search_returns_complete_event_without_other_recipe(rows):
    result = es.search_evidence("TFPT outcome_state:success")
    assert result["count"] == 1
    event = result["results"][0]
    assert event["entry_ids"] == ["ke_a", "ke_b"]
    assert all(e["experiment_event_id"] == "run-1" for e in event["entries"])
    assert event["source_locators"][0]["locator"]["pdf_page"] == 7
    assert event["training_eligible"] is False


def test_same_group_different_events_are_not_combined(rows):
    result = es.read_experiment_evidence("42", "G1")
    assert result["ambiguous"] and not result["found"]
    assert len(result["results"]) == 2
    assert es.read_experiment_evidence("42", "run-2")["entry_ids"] == ["ke_c"]


def test_conflicting_conditions_preserve_every_value(rows):
    rows.append(entry("ke_d", conditions={"temperature_c": "90"}))
    event = es.read_experiment_evidence("42", "run-1")
    assert {v["value"] for v in event["condition_conflicts"]["temperature_c"]} == {"100", "90"}
    assert event["conditions"][0]["values"]["temperature_c"] == "100"


def test_legacy_confirmed_is_only_unreviewed_clue(rows):
    rows[:] = [entry("legacy", review_status=None, status="confirmed")]
    result = es.search_evidence("TFPT")
    assert result["results"] == [] and result["clues"]
    explicit = es.search_evidence("TFPT 未审核")
    assert explicit["count"] == 1
    assert explicit["results"][0]["claims"]["reported_facts"] == []


def test_claims_and_agent_review_are_not_promoted(rows):
    rows.extend([entry("hyp", claim_type="exploration_hypothesis", evidence="推测机制"),
                 entry("interp", claim_type="author_interpretation"),
                 entry("agent", review_status="agent_checked"),
                 entry("bad", review_status="rejected")])
    event = es.read_experiment_evidence("42", "run-1")
    assert [r["entry_id"] for r in event["claims"]["exploration_hypotheses"]] == ["hyp"]
    assert [r["entry_id"] for r in event["claims"]["author_interpretations"]] == ["interp"]
    assert all(r["entry_id"] != "bad" for r in event["claims"]["reported_facts"])
    assert any("不代表人工核准" in w for w in event["warnings"])


def test_exact_structure_match_not_chemical_similarity(rows):
    rows[0]["ald_smiles"] = "CCO"
    rows[2]["ald_smiles"] = "CCCO"
    result = es.search_evidence("smiles:OCC")
    assert [e["experiment_event_id"] for e in result["results"]] == ["run-1"]


def test_own_pair_precedes_other_sample_name_in_shared_materials_quote(rows):
    rows[:] = [entry("ke_context", event="a-first", evidence="TFPT synthesis",
                     monomer_pair_names="TFPT + BD-CF3",
                     source_locator={"pdf_page":5,"quote":"TFPT, TFBT and TPT materials"}),
               entry("ke_target", event="z-target", evidence="Membrane prepared",
                     monomer_pair_names="TFBT + BD-CF3")]
    first = es.search_evidence("TFBT", top_k=1)
    assert first["results"][0]["experiment_event_id"] == "z-target"
    assert es.search_evidence("TFBT", top_k=5)["matched_count"] == 2


def test_actual_conditions_precede_other_row_in_shared_table_quote(rows):
    quote = {"pdf_page":42,"quote":"Glass YES; PTFE NO"}
    rows[:] = [entry("ke_glass", event="a-glass", evidence="Membrane YES",
                     conditions={"vessel":"Glass"}, source_locator=quote),
               entry("ke_ptfe", event="z-ptfe", evidence="Membrane NO",
                     conditions={"vessel":"PTFE"}, source_locator=quote)]
    assert es.search_evidence("PTFE", top_k=1)["results"][0]["experiment_event_id"] == "z-ptfe"


def test_candidate_source_names_do_not_override_actual_candidate_identity(rows):
    rows[:] = [entry("ke_context", event="a-context", evidence="TFPT synthesis",
                     monomer_identity_candidates=[{"name":"TFPT","full_name":"triazine trialdehyde",
                         "source_locators":[{"quote":"TFPT TFBT TTFT"}]}]),
               entry("ke_target", event="z-target", evidence="Membrane prepared",
                     monomer_identity_candidates=[{"name":"TFBT","full_name":"biphenyl trialdehyde"}])]
    result = es.search_evidence("TFBT", top_k=1)
    assert result["results"][0]["experiment_event_id"] == "z-target"


def test_full_protocol_over_200_chars_and_explicit_clip(rows):
    passage = "protocol " * 300
    rows[0]["evidence"] = passage
    result = es.search_evidence("protocol")
    assert result["results"][0]["entries"][0]["evidence"] == passage
    text = es.format_evidence_results(result, max_chars=700)
    assert "已截断" in text and "kb:42:run-1" in text and "/evidence/experiment/42/run-1" in text


def test_reads_do_not_change_store_or_training_flag(tmp_path, monkeypatch):
    from src.literature import knowledge
    path = tmp_path / "knowledge_entries.jsonl"
    path.write_text(json.dumps(entry("ke_read", training_eligible=True)), encoding="utf-8")
    monkeypatch.setattr(knowledge, "ENTRIES_PATH", path)
    original = path.read_bytes()
    assert es.search_evidence("TFPT")["count"] == 1
    assert es.read_experiment_evidence("42", "run-1")["training_eligible"] is False
    assert path.read_bytes() == original


def test_missing_event_and_scoped_search(rows):
    assert not es.read_experiment_evidence("99", "run-1")["found"]
    assert es.search_evidence("", paper_id="42", experiment_event_id="run-2")["count"] == 1


def test_pending_recipe_is_never_merged_into_verified_facts(rows):
    rows.append(entry("pending", review_status="unreviewed",
                      conditions={"temperature_c": "160"}))
    event = es.search_evidence("TFPT")["results"][0]
    assert all(e["entry_id"] != "pending" for e in event["claims"]["reported_facts"])
    assert event["claims"]["pending_or_calculated"][0]["entry_id"] == "pending"


def test_multiple_and_field_specific_locators_are_kept(rows):
    rows[0]["source_locators"] = [{"pdf_page": 8, "table": "S1"}, {"pdf_page": 11}]
    rows[0]["field_evidence"] = {"temperature_c": [{"pdf_page": 8, "table": "S1"}]}
    event = es.read_experiment_evidence("42", "run-1")
    source = event["source_locators"][0]
    assert len(source["source_locators"]) == 2
    assert source["field_evidence"]["temperature_c"][0]["pdf_page"] == 8


def test_legacy_group_and_explicit_event_same_id_never_merge(rows):
    rows[:] = [entry("stable", event="E1", group_id="E1"),
               entry("old", event="", group_id="E1")]
    result = es.search_evidence("TFPT")
    assert len(result["results"]) == 2
    assert es.read_experiment_evidence("42", "E1")["entry_ids"] == ["stable"]
    legacy = es.read_experiment_evidence("42", "E1", event_namespace="legacy")
    assert legacy["entry_ids"] == ["old"]
    assert legacy["read_url"].endswith("?event_namespace=legacy")


def test_existing_legacy_group_does_not_hide_alias_ambiguity(rows):
    rows[:] = [entry("old", event="", group_id="E1"),
               entry("first", event="run-a", group_id="E1"),
               entry("second", event="run-b", group_id="E1")]
    result = es.read_experiment_evidence("42", "E1")
    assert not result["found"] and result["ambiguous"]
    assert len(result["results"]) == 3


def test_reference_namespace_cannot_collide_with_literal_legacy_event_id(rows):
    rows[:] = [entry("stable", event="legacy:E1"), entry("old", event="", group_id="E1")]
    events = es.search_evidence("TFPT")["results"]
    assert len({e["evidence_ref"] for e in events}) == 2
    assert any(e["evidence_ref"] == "kb:42:legacy%3AE1" for e in events)


def test_pending_field_cannot_hide_behind_agent_checked_entry(rows):
    rows[0]["review_status"] = "agent_checked"
    rows[0]["field_review_status"] = {"conditions": "unreviewed", "identity": "agent_checked"}
    event = es.read_experiment_evidence("42", "run-1")
    assert "ke_a" not in {e["entry_id"] for e in event["claims"]["reported_facts"]}
    assert "ke_a" in {e["entry_id"] for e in event["claims"]["pending_or_calculated"]}
    assert any("conditions" in warning and "字段核验" in warning for warning in event["warnings"])


def test_explicit_store_path_never_reads_default_library(tmp_path, monkeypatch):
    default = tmp_path / "default.jsonl"
    default.write_text(json.dumps(entry("secret", evidence="SECRET_SENTINEL")), encoding="utf-8")
    monkeypatch.setattr(es, "_load_entries", lambda: [json.loads(default.read_text(encoding="utf-8"))])
    other = tmp_path / "other.jsonl"
    other.write_text(json.dumps(entry("public", event="public-event", evidence="Public TFPT experiment")), encoding="utf-8")
    original = default.read_bytes(), other.read_bytes()
    result = es.search_evidence("TFPT", entries_path=other)
    assert result["results"][0]["entry_ids"] == ["public"]
    assert "SECRET_SENTINEL" not in json.dumps(result)
    assert es.read_experiment_evidence("42", "run-1", entries_path=other)["found"] is False
    assert es.read_experiment_evidence("42", "public-event", entries_path=other)["found"]
    assert (default.read_bytes(), other.read_bytes()) == original


@pytest.mark.parametrize("exists", [True, False])
def test_empty_or_missing_explicit_store_cannot_fall_back(tmp_path, monkeypatch, exists):
    monkeypatch.setattr(es, "_load_entries", lambda: [entry("secret", evidence="SECRET_SENTINEL")])
    path = tmp_path / "explicit.jsonl"
    if exists:
        path.write_text("", encoding="utf-8")
    assert es.search_evidence("", entries_path=path)["count"] == 0
    assert not es.read_experiment_evidence("42", "run-1", entries_path=path)["found"]
