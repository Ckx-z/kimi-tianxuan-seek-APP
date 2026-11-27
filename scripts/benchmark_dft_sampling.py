"""Compare two DFT sampling flows on named systems without touching app data."""

from __future__ import annotations

import argparse
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import mkdtemp
from time import perf_counter
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
TAPT = "Nc1ccc(-c2nc(-c3ccc(N)cc3)nc(-c3ccc(N)cc3)n2)cc1"
DMTA = "O=Cc1cc(OC)c(C=O)cc1OC"
SYSTEMS = {
    "water": ("O", "O", "pair", 1),
    "acetamide": ("CC(N)=O", "CC(N)=O", "pair", 21),
    "benzene": ("c1ccccc1", "c1ccccc1", "pair", 24),
    "water-pentanol": ("O", "CCCCCO", "pair", None),
    "tapt-dmta-water": (DMTA, TAPT, "solvent", None),
    "tapt-dmta-stack": (DMTA, TAPT, "self_stack", None),
}


def load_baseline(ref, workspace):
    revision = subprocess.check_output(
        ["git", "rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=ROOT, text=True).strip()
    path = workspace / "baseline_engine.py"
    path.write_bytes(subprocess.check_output(
        ["git", "show", f"{revision}:src/dft/engine.py"], cwd=ROOT))
    spec = importlib.util.spec_from_file_location("src.dft.benchmark_old_engine", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return revision, module


def reference(source, identifier):
    label = rf"""\['%s-%s(?:-dimer)?'\s*%\s*\(dbse,\s*'{identifier}'\s*\)\]"""
    energy = re.search(rf"^BIND{label}\s*=\s*([-\d.]+)", source, re.M)
    atoms = re.search(rf'^GEOS{label}\s*=\s*qcdb.Molecule\("""(.*?)"""\)', source, re.M | re.S)
    if energy is None or atoms is None:
        raise ValueError(f"S66 entry {identifier} missing")
    fragments = [[line.split() for line in section.splitlines() if len(line.split()) == 4]
                 for section in atoms[1].split("--")]
    rows = [" ".join(parts) for fragment in fragments for parts in fragment]
    return {"ccsdt_cbs_kcal": float(energy[1]), "n_a": len(fragments[0]),
            "xyz": f"{len(rows)}\nS66 #{identifier}\n" + "\n".join(rows) + "\n"}


def fixed_interaction(module, geom, xyz, n_a, workspace):
    symbols, atoms = geom.read_xyz(xyz)
    files = [xyz]
    for names, coords in ((symbols[:n_a], atoms[:n_a]), (symbols[n_a:], atoms[n_a:])):
        files.append(f"{len(names)}\n\n" + "\n".join(
            f"{symbol} {x:.10f} {y:.10f} {z:.10f}" for symbol, (x, y, z) in zip(names, coords)) + "\n")
    energies = [module.parse_energy(module._run_xtb(
        item, module.METHODS["gfn2"]["args"], workspace / str(i), module.method_timeout("gfn2"), opt=False)[0])
                for i, item in enumerate(files)]
    if any(energy is None for energy in energies):
        raise module.DftError("GFN2 单点未返回能量")
    return (energies[0] - energies[1] - energies[2]) * module.HARTREE_TO_KCAL


def evaluate(module, geom, case, seed, samples, workspace, check_reference):
    a, b, mode, _ = case
    screen = module.screen_complex_xtb

    def seeded(*args, **kwargs):
        return screen(*args, seed=seed, **kwargs)

    start = perf_counter()
    try:
        with patch.object(module, "screen_complex_xtb", seeded):
            if mode == "pair":
                result = module.compute_pair_binding(a, b, n_samples=samples, jobs_root=workspace)
            else:
                result = module.compute_binding(
                    a, b, n_samples=samples, x_type=mode, jobs_root=workspace,
                    solvent_id="water" if mode == "solvent" else None)
        elapsed = perf_counter() - start
        sampling = result["sampling"]
        n_a = result["fragment_ranges"]["a"][1]
        xyz = result["complex_xyz"]
        row = {
            "seconds": round(elapsed, 3), "atoms": result["complex_atom_count"], "geometry": result["geometry"],
            "e_bind_kj": result["e_bind_kj"], "poses": sampling["n_samples"],
            "retained": sampling["relaxations"], "initial_kinds": [trial["kind"] for trial in sampling["trials"]],
            "selected_kind": sampling["best_kind"], "xyz": xyz,
        }
        if check_reference:
            row["fixed_interaction_kcal"] = fixed_interaction(module, geom, xyz, n_a, workspace / "fixed")
        return row
    except (module.DftError, ValueError) as exc:
        return {"seconds": round(perf_counter() - start, 3), "error": str(exc)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", default="7e1a216")
    parser.add_argument("--s66", type=Path, help="Installed Psi4 S66.py with reference geometries and energies")
    parser.add_argument("--case", choices=SYSTEMS, action="append")
    parser.add_argument("--seed", type=int, action="append")
    parser.add_argument("--samples", type=int, choices=range(2, 65), default=8,
                        metavar="2–64")
    args = parser.parse_args()

    scratch = ROOT / ".tmp_xtb"
    scratch.mkdir(exist_ok=True)
    workspace = Path(mkdtemp(prefix="dft-benchmark-", dir=scratch))
    os.environ.update(COF_DATA_DIR=str(workspace / "data"), TEMP=str(workspace), TMP=str(workspace),
                      OMP_NUM_THREADS=os.environ.get("OMP_NUM_THREADS", "2"))
    sys.path.insert(0, str(ROOT))
    from rdkit import rdBase
    from src.dft import engine, geometry

    revision, baseline = load_baseline(args.baseline, workspace)
    reference_bytes = args.s66.read_bytes() if args.s66 else None
    report = {"baseline": revision, "rdkit": rdBase.rdkitVersion, "samples": args.samples,
              "threads": os.environ["OMP_NUM_THREADS"], "seeds": args.seed or [42, 101, 202],
              "s66_sha256": sha256(reference_bytes).hexdigest() if reference_bytes else None, "systems": {}}
    output = workspace / "results.json"
    print(output, flush=True)
    for name in args.case or SYSTEMS:
        system = SYSTEMS[name]
        ref = reference(reference_bytes.decode("utf-8"), system[-1]) if reference_bytes and system[-1] else None
        record = report["systems"][name] = {"reference": ref, "before": [], "after": []}
        for seed in report["seeds"]:
            for label, code in (("before", baseline), ("after", engine)):
                row = evaluate(code, geometry, system, seed, args.samples, workspace / f"{name}-{label}-{seed}", bool(ref))
                record[label].append({"seed": seed, **row})
                output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                print(name, seed, label, round(row["seconds"], 2), row.get("selected_kind"), row.get("error", ""), flush=True)
    return int(any("error" in row for record in report["systems"].values()
                   for lane in ("before", "after") for row in record[lane]))


if __name__ == "__main__":
    raise SystemExit(main())
