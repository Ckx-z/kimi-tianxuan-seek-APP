"""Regressions for DFT geometry, cache identity and final energy ranking."""

from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from src.dft import cache, conformers, engine, geometry, jobs, psi4_backend


WATER_PAIR = "6\nwater dimer\nO 0 0 0\nH 1 0 0\nH -0.3 0.9 0\nO 2.9 0 0\nH 3.2 0.9 0\nH 3.2 -0.9 0\n"
WATER_FAR = WATER_PAIR.replace("O 2.9", "O 8.9").replace("H 3.2", "H 9.2")
ENERGY = "| TOTAL ENERGY -10.0000000 Eh |\n"


def test_xyz_identity_and_fragment_boundary():
    formatted = WATER_PAIR.replace("water dimer", "").replace("O 0 0 0", "O 0.0  -0.0  0.0")
    assert geometry.xyz_fingerprint(formatted) == geometry.xyz_fingerprint(WATER_PAIR)
    assert geometry.xyz_fingerprint(WATER_FAR) != geometry.xyz_fingerprint(WATER_PAIR)
    assert engine.fragment_atom_counts("O", "O", formatted) == (3, 3)
    with pytest.raises(engine.DftError, match="片段组成不一致"):
        engine.fragment_atom_counts("O", "N", WATER_PAIR)
    with pytest.raises(engine.DftError, match="有限数值"):
        engine.fragment_atom_counts("O", "O", WATER_PAIR.replace("O 2.9", "O nan"))


def test_detects_separation_and_unexpected_cross_fragment_bonds():
    assert geometry.inspect_complex(WATER_PAIR, WATER_FAR, 3)["contact"] == "separated"
    with pytest.raises(ValueError, match="共价键范围"):
        geometry.inspect_complex(WATER_PAIR, WATER_PAIR.replace("O 2.9", "O 1.75"), 3)


def test_cache_keys_separate_external_pose_and_psi4_relaxation(monkeypatch):
    def key(**kwargs):
        return jobs.probe_cache_key("O", "O", "precision", mode="pair", backend="psi4", **kwargs)[0]

    assert key() == key(optimize=False)
    assert len({key(), key(optimize=True), key(complex_xyz=WATER_PAIR), key(complex_xyz=WATER_FAR)}) == 4
    assert key(complex_xyz=WATER_PAIR, n_samples=12) == key(complex_xyz=WATER_PAIR, n_samples=1)
    assert key(with_props=False) != key()
    legacy = cache.cache_key("O", "pair:O", "wb97xd3bj_svp", mode="pair", backend="psi4", sampler_tag="mc0")
    assert key() != legacy
    auto = key()
    monkeypatch.setenv("COF_DFT_MC_SAMPLES", "7")
    assert key() != auto


def test_cache_delete_targets_only_the_submitted_placement(tmp_path, monkeypatch):
    from api.routers.dft import router
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(router)
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path)
    request = {"ald_smiles": "O", "amine_smiles": "O", "method": "precision", "mode": "pair", "backend": "psi4"}
    keys = [jobs.probe_cache_key("O", "O", "precision", mode="pair", backend="psi4",
                                 optimize=True, complex_xyz=xyz)[0] for xyz in (WATER_PAIR, WATER_FAR)]
    for key in keys:
        cache.save_cache(key, {"stored": True})
    response = TestClient(app).post("/api/dft/cache/delete", json={**request, "optimize": True, "complex_xyz": WATER_PAIR})
    assert response.json() == {"deleted": True, "key": keys[0][:12]}
    assert cache.load_cache(keys[0]) is None
    assert cache.load_cache(keys[1]) == {"stored": True}


@pytest.mark.parametrize("success", [False, True])
def test_xtb_uses_convergence_message_even_when_marker_exists(tmp_path, monkeypatch, success):
    monkeypatch.setattr(engine, "xtb_binary", lambda: Path("xtb.exe"))

    def fake_process(*args, cwd, **kwargs):
        Path(cwd, "xtbopt.xyz").write_text(WATER_PAIR, encoding="utf-8")
        Path(cwd, ".xtboptok").touch()
        message = "GEOMETRY OPTIMIZATION CONVERGED AFTER 5 ITERATIONS" if success else \
            "FAILED TO CONVERGE GEOMETRY OPTIMIZATION IN 1 ITERATIONS"
        return SimpleNamespace(returncode=0, communicate=lambda **kw: (ENERGY + message, "normal termination of xtb"))

    monkeypatch.setattr(engine.subprocess, "Popen", fake_process)
    if success:
        assert engine._run_xtb(WATER_PAIR, ["--gfn", "2"], tmp_path, 10)[1] == WATER_PAIR
    else:
        with pytest.raises(engine.DftError, match="未收敛"):
            engine._run_xtb(WATER_PAIR, ["--gfn", "2"], tmp_path, 10)


def test_final_relaxation_reranks_valid_contact_on_one_method(tmp_path, monkeypatch):
    candidates = [{"id": name, "kind": name, "xyz": WATER_PAIR.replace("water dimer", name),
                   "initial_xyz": WATER_PAIR} for name in ("first", "separated", "winner")]
    monkeypatch.setattr(engine, "screen_complex_xtb", lambda *a, **kw: {
        "n_samples": 8, "best_kind": "first", "screen_level": "gfn2sp", "trials": [], "candidates": candidates})

    def fake_xtb(xyz, args, workdir, timeout):
        assert args == ["--gfn", "2"]
        pose = xyz.splitlines()[1]
        energy = {"first": -10.0, "separated": -10.4, "winner": -10.2}[pose]
        return f"| TOTAL ENERGY {energy:.8f} Eh |", WATER_FAR if pose == "separated" else WATER_PAIR

    monkeypatch.setattr(engine, "_run_xtb", fake_xtb)
    _, _, selected, sampling = engine.relax_complex(
        "O", "O", "gfn2", tmp_path, n_a=3, n_samples=8, complex_xyz=None, on_stage=lambda hint: None)
    assert selected["selected_pose"] == "winner"
    assert sampling["best_kind"] == "winner"
    assert len(sampling["relaxations"]) == 3


def test_complex_gallery_does_not_rank_failed_gfn2_with_force_field(tmp_path, monkeypatch):
    monkeypatch.setattr(conformers.tempfile, "mkdtemp", lambda **kw: str(tmp_path / "gallery"))

    def fake_xtb(xyz, args, workdir, timeout, opt=True):
        if "rejected" in xyz and "--gfn" in args:
            raise engine.DftError("GFN2 失败")
        energy = -99 if "--gfnff" in args else -10
        return f"| TOTAL ENERGY {energy:.8f} Eh |", xyz if opt else None

    monkeypatch.setattr(engine, "_run_xtb", fake_xtb)
    candidates = [{"xyz": WATER_PAIR, "n_b": 3},
                  {"xyz": WATER_PAIR.replace("water dimer", "rejected"), "n_b": 3}]
    ranked = conformers._complex_rank_with_xtb(candidates, 3, 20.0, 8)
    assert [row["xyz"] for row in ranked] == [WATER_PAIR]
    assert ranked[0]["energy_method"] == "gfn2"


def test_psi4_requested_optimization_needs_reported_convergence(tmp_path):
    record = {"initial_xyz": WATER_PAIR, "source": "external", "level": "gfn2"}
    with pytest.raises(engine.DftError, match="未返回已收敛"):
        psi4_backend._result_geometry(WATER_PAIR, record, 3, {}, tmp_path, True)
    _, detail = psi4_backend._result_geometry(WATER_PAIR, record, 3, {}, tmp_path, False)
    assert detail["status"] == "single_point"


def test_export_saved_xyz_does_not_create_a_calculation(monkeypatch):
    from api.routers.dft import router
    from fastapi import FastAPI

    def unexpected(*args, **kwargs):
        pytest.fail("export submitted a calculation")

    monkeypatch.setattr(jobs, "create_job", unexpected)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    response = client.post("/api/dft/export?format=orca", json={"xyz": WATER_PAIR, "method": "gfn2"})
    assert response.status_code == 200
    assert "O 2.9 0 0" in response.text
    assert client.post("/api/dft/export", json={"xyz": "bad"}).status_code == 400


def test_dft_backend_status_can_bypass_crest_probe(monkeypatch):
    from api.routers.dft import router
    from fastapi import FastAPI

    def unexpected():
        pytest.fail("DFT backend status probed CREST")

    monkeypatch.setattr(conformers, "conformer_engines", unexpected)
    monkeypatch.setattr(psi4_backend, "detect_psi4", lambda: {
        "installed": True, "version": "1.11", "path": "psi4-python", "reason": "ok"})
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get("/api/dft/backends?include_conformers=false")
    assert response.status_code == 200
    assert response.json()["backends"]["psi4"]["installed"]
    assert "conformer_engines" not in response.json()


@pytest.mark.parametrize("optimize", [False, True])
def test_psi4_ranks_distinct_candidates_before_optimizing_one(tmp_path, monkeypatch, optimize):
    close = WATER_PAIR.replace("O 2.9", "O 3.45").replace("H 3.2", "H 3.75")
    sampling = {"relaxations": [
        {"id": "pose-1", "kind": "surface", "status": "converged", "contact": "associated",
         "xyz": WATER_PAIR, "initial_xyz": WATER_PAIR, "e_hartree": -11.0},
        {"id": "pose-2", "kind": "mc", "status": "converged", "contact": "associated",
         "xyz": close, "initial_xyz": close, "e_hartree": -10.9},
        {"id": "pose-3", "kind": "mc", "status": "converged", "contact": "associated",
         "xyz": close, "initial_xyz": close, "e_hartree": -10.8},
    ]}
    calls = []

    def fake_calculation(xyz, provenance, n_a, n_atoms, method, directory, **options):
        calls.append((provenance["selected_pose"], options["optimize"], options["with_props"]))
        return {"e_bind_kj": -5 if xyz == WATER_PAIR else -10}, xyz, {**provenance, "contact": "associated"}, directory

    monkeypatch.setattr(psi4_backend, "_calculate_geometry", fake_calculation)
    _, xyz, provenance, _ = psi4_backend._calculate_complex(
        WATER_PAIR, {"selected_pose": "pose-1"}, sampling, 3, 6, "wb97xd3bj_svp", tmp_path,
        optimize=optimize, with_props=optimize, threads=1, candidates=3, stage=lambda _: None,
        cancel_event=None)
    assert xyz == close and provenance["selected_pose"] == "pose-2"
    assert calls == [("pose-1", False, False), ("pose-2", False, False)] + (
        [("pose-2", True, True)] if optimize else [])
    assert sampling["psi4_review"]["complete"]
    assert sampling["best_kind"] == "mc"


def test_psi4_candidate_budget_is_part_of_automatic_cache():
    options = {"mode": "pair", "backend": "psi4"}
    assert jobs.probe_cache_key("O", "O", "precision", **options) != jobs.probe_cache_key(
        "O", "O", "precision", **options, psi4_candidates=3)
    assert jobs.probe_cache_key("O", "O", "precision", **options, complex_xyz=WATER_PAIR) == jobs.probe_cache_key(
        "O", "O", "precision", **options, complex_xyz=WATER_PAIR, psi4_candidates=3)


def test_flexible_fragment_uses_fixed_pose_budget():
    poses = engine.sample_complex_orientations("O", "CCCCCO", n_samples=8, seed=42)
    assert len(poses) == 8
    alternative = next(pose for pose in poses if pose["kind"] == "internal_conformer")
    assert engine.fragment_atom_counts("O", "CCCCCO", alternative["xyz"])[0] == 3


def test_psi4_external_launch_drops_frozen_search_paths(tmp_path, monkeypatch):
    import ctypes
    import os
    import sys

    bundle = tmp_path / "_internal"
    conda = tmp_path / "psi4-env"
    outside = tmp_path / "outside"
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, (bundle, bundle / "bin", outside))))
    assert psi4_backend._psi4_environment(str(conda / "python.exe"))["PATH"].split(os.pathsep) == list(
        map(str, (conda, conda / "Library" / "bin", conda / "Scripts", outside)))

    calls = []

    def get_directory(_, buffer):
        buffer.value = str(bundle)
        return len(buffer.value)

    def set_directory(path):
        calls.append(path)
        return 1

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: SimpleNamespace(
        GetDllDirectoryW=get_directory, SetDllDirectoryW=set_directory), raising=False)
    with pytest.raises(RuntimeError, match="spawn failed"):
        with psi4_backend._external_psi4_dll_search():
            assert calls == [None]
            raise RuntimeError("spawn failed")
    assert calls == [None, str(bundle)]


def test_psi4_unwritable_scratch_uses_relative_job_directory(tmp_path, monkeypatch):
    occupied = tmp_path / "not-a-directory"
    occupied.write_text("existing", encoding="utf-8")
    run_dir = tmp_path / "任务"
    run_dir.mkdir()
    monkeypatch.setattr(psi4_backend.runtime_config, "psi4_scratch_dir", lambda: occupied)
    assert psi4_backend._prepare_psi4_scratch(run_dir) == "scratch"
    assert (run_dir / "scratch").is_dir()
