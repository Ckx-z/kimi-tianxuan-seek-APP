"""Versioned candidate features; legacy checkpoints keep their old semantics.

No cache is written here. Callers persist features only in their experiment
directory. Partial-charge dipoles are explicitly a centroid-origin proxy,
not DFT dipoles; charged structures receive a missingness indicator.
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np
import pandas as pd
from rdkit import Chem
from rdkit.Chem import AllChem

from .descriptors import compute_pair_features
from .chemistry.conformer import _generate_conformers, _aromatic_planarity_rmsd, _reaction_site_h_shielding
from .chemistry import hard_rules

VERSION = "evidence_v1"
ALDEHYDE = Chem.MolFromSmarts("[CX3H](=O)")
PRIMARY_AMINE = Chem.MolFromSmarts("[NX3H2;!$(N[C,S]=O);!$(NO);!$(N=O)]")
CONDITION_NUMERIC = ("temperature_c", "planned_reaction_hours", "acid_molar", "salt_molar",
                     "microwave_watts", "aniline_equiv", "acid_stock_molar", "solvent_first_volume_fraction")
CONDITION_BOOLEAN = ("room_temperature", "microwave", "stirring", "water_present", "substrate_present",
                     "aldehyde_activation", "amine_activation")
CONDITION_CATEGORIES = {
    "method": ("interfacial", "vapor", "solid_state", "assembly", "sol_gel"),
    "wetting_phase": ("organic", "aqueous"),
    "vessel": ("glass", "ptfe"),
    "heating_method": ("microwave", "oven", "oil_bath"),
    "solvent_components": ("toluene/chloroform", "mesitylene/n-butanol", "mesitylene/1,4-dioxane",
                           "1,2-dichlorobenzene/n-butanol"),
    "salt_kind": ("none", "Na2SO4", "NaNO3", "NaCl", "KCl", "LiCl", "NaHCO3", "Na2CO3", "Na3PO4", "Na2WO4"),
    "solvent_kind": ("dcm", "chloroform", "toluene", "benzene", "dioxane", "n_butanol", "mesitylene", "odcb", "mixed"),
}


def condition_features(record: dict) -> dict:
    """Input protocol only. Formation time/crystallinity/film type are outcomes."""
    features = {}
    for key in CONDITION_NUMERIC + CONDITION_BOOLEAN:
        value = record.get(key)
        valid = isinstance(value, (int, float, np.integer, np.floating)) and np.isfinite(value)
        features[f"cond_{key}"] = float(value) if valid else 0.0
        features[f"cond_{key}_missing"] = float(not valid)
    for key, categories in CONDITION_CATEGORIES.items():
        value = record.get(key)
        for category in categories:
            features[f"cond_{key}_{category}"] = float(value == category)
        features[f"cond_{key}_unknown"] = float(value not in categories)
    return features


def partial_charge_dipole_debye(mol: Chem.Mol, conformer_id: int) -> float | None:
    """MMFF point-charge proxy for a neutral molecule, in Debye."""
    if Chem.GetFormalCharge(mol) != 0 or len(Chem.GetMolFrags(mol)) != 1:
        return None
    properties = AllChem.MMFFGetMoleculeProperties(mol)
    if properties is None:
        return None
    charges = np.array([properties.GetMMFFPartialCharge(i) for i in range(mol.GetNumAtoms())])
    positions = mol.GetConformer(conformer_id).GetPositions()
    vector = np.sum(charges[:, None] * (positions - positions.mean(axis=0)), axis=0)
    return float(np.linalg.norm(vector) * 4.80320471257) if np.isfinite(vector).all() else None


@lru_cache(maxsize=8192)
def corrected_geometry(smiles: str, n_confs: int = 5, seed: int = 42) -> dict:
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError("Invalid structure cannot become a zero feature vector")
    conformers = _generate_conformers(mol, n_confs, seed)
    if not conformers:
        return {"geometry_missing": 1.0, "aromatic_plane_rmsd": 0.0, "site_h_nearby": 0.0,
                "partial_charge_dipole_debye": 0.0, "dipole_missing": 1.0}
    planes, shields, dipoles = [], [], []
    for mol_h, cid in conformers:
        # The legacy implementation passed the molecule without conformers.
        planes.append(_aromatic_planarity_rmsd(mol_h, cid))
        shields.append(_reaction_site_h_shielding(mol_h, cid))
        dipole = partial_charge_dipole_debye(mol_h, cid)
        if dipole is not None:
            dipoles.append(dipole)
    return {"geometry_missing": 0.0, "aromatic_plane_rmsd": float(np.mean(planes)),
            "site_h_nearby": float(np.mean(shields)),
            "partial_charge_dipole_debye": float(np.mean(dipoles)) if dipoles else 0.0,
            "dipole_missing": float(not dipoles)}


def featurize_evidence_dataframe(df: pd.DataFrame, use_3d: bool = False,
                                 n_confs: int = 5, seed: int = 42, use_conditions: bool = False) -> pd.DataFrame:
    rows = []
    for record in df.to_dict("records"):
        a, b = record["aldehyde_smiles"], record["amine_smiles"]
        amol, bmol = Chem.MolFromSmiles(a), Chem.MolFromSmiles(b)
        if amol is None or bmol is None:
            raise ValueError("Evidence features require verified, parseable structures")
        features = compute_pair_features(a, b, use_rules=True, reduced_rules=True, use_3d=False)
        # Remove constant legacy columns and replace string-matched rules with
        # explicit counts. Do not change any existing production column values.
        for key in ("无有效醛基", "无有效伯胺", "醛基数不匹配", "胺基数不匹配", "非对位(邻位)"):
            features.pop("rule_" + key, None)
        fa, fb = len(amol.GetSubstructMatches(ALDEHYDE)), len(bmol.GetSubstructMatches(PRIMARY_AMINE))
        features["ev_no_aldehyde"] = float(fa == 0)
        features["ev_no_primary_amine"] = float(fb == 0)
        features["ev_aldehyde_sites"] = float(fa)
        features["ev_primary_amine_sites"] = float(fb)
        features["ev_amine_net_charge"] = float(Chem.GetFormalCharge(bmol))
        violations, _, _ = hard_rules.check_hard_constraints(a, b, mode="core")
        # The legacy substring matcher merges the meta/ortho labels because
        # both start with '非对位'. New columns use exact violation identity.
        for name in ("非对位(间位)", "非对位(邻位)"):
            features.pop("rule_" + name, None)
            features["ev_rule_" + name] = float(name in violations)
        if use_3d:
            for prefix, smiles in (("ald", a), ("amine", b)):
                for name, value in corrected_geometry(smiles, n_confs, seed).items():
                    features[f"ev_{prefix}_{name}"] = value
        if use_conditions:
            features.update(condition_features(record))
        rows.append(features)
    return pd.DataFrame(rows, index=df.index).astype(float)
