"""XYZ validation and contact analysis for two-fragment calculations."""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json

import numpy as np
from rdkit import Chem


_PERIODIC_TABLE = Chem.GetPeriodicTable()
_ELEMENTS = {_PERIODIC_TABLE.GetElementSymbol(number): number for number in range(1, 119)}


def read_xyz(xyz: str) -> tuple[tuple[str, ...], np.ndarray]:
    """Read one XYZ structure, retaining the atom order and blank comment line."""
    lines = xyz.lstrip().splitlines()
    try:
        count = int(lines[0])
    except (IndexError, ValueError) as exc:
        raise ValueError("XYZ 第一行必须为原子数") from exc
    atoms = [line.split() for line in lines[2:] if line.strip()]
    if count < 1 or len(atoms) != count:
        raise ValueError(f"XYZ 原子数（{count}）与坐标行数（{len(atoms)}）不一致")
    if any(len(atom) < 4 or atom[0] not in _ELEMENTS for atom in atoms):
        raise ValueError("XYZ 坐标行缺少坐标或包含未知元素")
    try:
        positions = np.array([[float(value) for value in atom[1:4]] for atom in atoms])
    except ValueError as exc:
        raise ValueError("XYZ 坐标必须为数字") from exc
    if not np.isfinite(positions).all():
        raise ValueError("XYZ 坐标必须为有限数值")
    return tuple(atom[0] for atom in atoms), positions


def xyz_fingerprint(xyz: str) -> str:
    """Identify ordered coordinates independently of XYZ comments and formatting."""
    symbols, positions = read_xyz(xyz)
    positions[positions == 0] = 0.0  # Normalize negative zero.
    return sha256(json.dumps([symbols, positions.tolist()], separators=(",", ":")).encode()).hexdigest()


def fragment_elements(smiles: str) -> tuple[str, ...]:
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError("无法从 SMILES 确认片段组成")
    return tuple(atom.GetSymbol() for atom in Chem.AddHs(mol).GetAtoms())


def match_fragments(xyz: str, a_smiles: str, b_smiles: str) -> int:
    """Check fragment boundaries and composition without requiring a within-fragment atom order."""
    symbols, _ = read_xyz(xyz)
    a = fragment_elements(a_smiles)
    b = fragment_elements(b_smiles)
    if Counter(symbols[:len(a)]) != Counter(a) or Counter(symbols[len(a):]) != Counter(b):
        raise ValueError(f"XYZ 与片段组成不一致，应依次包含主体 {len(a)} 个原子和客体 {len(b)} 个原子（含氢）")
    return len(a)


def validate_atom_order(initial: str, final: str) -> None:
    if read_xyz(initial)[0] != read_xyz(final)[0]:
        raise ValueError("优化输出的原子数或元素顺序与输入不一致")


def _distances(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return np.linalg.norm(a[:, None, :] - b[None, :, :], axis=2)


def inspect_complex(initial: str, final: str, n_a: int) -> dict:
    """Describe contact and detect major connectivity changes by covalent radii.

    Distance checks distinguish suspicious reaction products from the intended
    noncovalent complex. They do not assign bond orders.
    """
    symbols, before = read_xyz(initial)
    final_symbols, after = read_xyz(final)
    if symbols != final_symbols or not 0 < n_a < len(symbols):
        raise ValueError("复合物原子顺序或片段边界与初猜不一致")

    numbers = [_ELEMENTS[symbol] for symbol in symbols]
    covalent = np.array([_PERIODIC_TABLE.GetRcovalent(number) for number in numbers])
    vdw = np.array([_PERIODIC_TABLE.GetRvdw(number) for number in numbers])
    inter = _distances(after[:n_a], after[n_a:])
    surface_gap = float((inter - (vdw[:n_a, None] + vdw[None, n_a:])).min())
    if np.any(inter < 1.10 * (covalent[:n_a, None] + covalent[None, n_a:])):
        raise ValueError("片段间距离进入共价键范围，可能穿插或发生意外成键")

    for fragment in (slice(None, n_a), slice(n_a, None)):
        orig = before[fragment]
        relaxed = after[fragment]
        radii = covalent[fragment]
        i, j = np.triu_indices(len(orig), k=1)
        scale = radii[i] + radii[j]
        d0 = np.linalg.norm(orig[i] - orig[j], axis=1)
        d1 = np.linalg.norm(relaxed[i] - relaxed[j], axis=1)
        broken = (d0 < 1.20 * scale) & (d1 > 1.55 * scale)
        formed = (d0 > 1.45 * scale) & (d1 < 1.10 * scale)
        if broken.any() or formed.any() or (d1 < 0.65 * scale).any():
            raise ValueError("片段内部几何异常，可能发生断键、成键或原子重叠")

    return {"contact": "separated" if surface_gap > 1.5 else "associated",
            "min_contact_angstrom": round(float(inter.min()), 3),
            "vdw_gap_angstrom": round(surface_gap, 3)}


def contact_distances(xyz: str, n_a: int) -> np.ndarray:
    """Interfragment heavy-atom distances for comparing poses in any rigid frame."""
    symbols, positions = read_xyz(xyz)
    heavy = np.array([symbol != "H" for symbol in symbols])
    a = positions[:n_a]
    b = positions[n_a:]
    return _distances(a[heavy[:n_a]] if heavy[:n_a].any() else a,
                      b[heavy[n_a:]] if heavy[n_a:].any() else b)
