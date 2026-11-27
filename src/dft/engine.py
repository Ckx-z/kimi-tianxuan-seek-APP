"""xTB 半经验计算引擎：缩合二聚体与第三物质 X 的结合能 + gap/偶极矩解析。

DFT 2.0 管线（docs/DFT2.0设计方案.md §一）：
    醛单体 + 胺单体 → [亚胺缩合] 二聚体 D（dimer.make_dimer）
    D 与 X 各自 RDKit ETKDG 3D + UFF 预优化 → xyz
           → xtb --opt（GFN-FF 或 GFN2-xTB）
           → E_bind = E(D·X 复合物) − E(D) − E(X)（hartree → kcal/mol、kJ/mol）

X（第三物质）四种类型（x_type）：
  - self_stack（默认）：X = D 自身（二聚体·二聚体堆积，π-π/自聚集倾向）
  - solvent：          X = 内置溶剂分子（SOLVENTS 表，solvent_id 指定）
  - other_dimer：      X = 另一组醛/胺单体缩合形成的二聚体
  - custom：           X = 自定义 SMILES 分子

复合物初猜：两分子各自独立 3D 化后多取向不重叠摆放（见 _orientations），
UFF 预优化取力场能量最低取向。

子进程约定：
  - 二进制在 resource_root()/vendor/xtb/bin/xtb.exe（frozen 时在 _MEIPASS 下）
  - 必须注入 XTBPATH=<vendor>/xtb/share/xtb，cwd 为任务临时目录
  - 超时：gfnff 60s / gfn2 300s（COF_DFT_TIMEOUT_GFNFF / COF_DFT_TIMEOUT_GFN2 可覆盖）
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from rdkit import Chem
from rdkit.Chem import AllChem, Lipinski

from . import geometry

try:
    from src import runtime_config
except ImportError:  # pragma: no cover - 直接以 src 为 sys.path 运行时
    import runtime_config  # type: ignore

try:
    from src.dft import dimer as dimer_mod
    DimerError = dimer_mod.DimerError
except ImportError:  # pragma: no cover
    from dft import dimer as dimer_mod  # type: ignore
    DimerError = dimer_mod.DimerError

logger = logging.getLogger(__name__)

HARTREE_TO_KCAL = 627.509
HARTREE_TO_KJ = 2625.5

# 方法档位：命令行参数 + 默认超时（秒）
METHODS: dict[str, dict] = {
    "gfnff": {"args": ["--gfnff"], "label": "GFN-FF 力场（快速）"},
    "gfn2": {"args": ["--gfn", "2"], "label": "GFN2-xTB（精确）"},
}
DEFAULT_TIMEOUT = {"gfnff": 60, "gfn2": 300}

_XTB_MAX_Z = 86  # GFN2-xTB / GFN-FF 参数化覆盖到 Rn

# 复合物原子数超过该阈值时给出「体系较大」进度提示
LARGE_SYSTEM_ATOMS = 150

# 第三物质 X 的可选类型
X_TYPES = ("self_stack", "solvent", "other_dimer", "custom")

# 计算模式：dimer（默认，醛胺缩合二聚体·X）| pair（任意双分子 A···B 直接结合）
MODES = ("dimer", "pair")

# pair 模式下 X 描述固定文案（dimer_smiles 置 null，无第三物质概念）
PAIR_X_DESCRIPTION = "A···B 直接结合"

# 内置常用溶剂表（DFT 2.0 §一：溶剂分子作为 X）
SOLVENTS: list[dict] = [
    {"id": "toluene", "name_zh": "甲苯", "smiles": "Cc1ccccc1"},
    {"id": "mesitylene", "name_zh": "均三甲苯", "smiles": "Cc1cc(C)cc(C)c1"},
    {"id": "dioxane", "name_zh": "1,4-二氧六环", "smiles": "C1COCCO1"},
    {"id": "dmf", "name_zh": "DMF（N,N-二甲基甲酰胺）", "smiles": "CN(C)C=O"},
    {"id": "water", "name_zh": "水", "smiles": "O"},
    {"id": "chloroform", "name_zh": "氯仿", "smiles": "ClC(Cl)Cl"},
    {"id": "ethanol", "name_zh": "乙醇", "smiles": "CCO"},
    {"id": "heptane", "name_zh": "正庚烷", "smiles": "CCCCCCC"},
]


class DftError(Exception):
    """计算失败的统一异常，message 为面向用户的中文原因。"""


class JobCancelledError(DftError):
    """任务被用户主动取消（与计算失败区分，终态记为 cancelled）。"""


def _cancel_kwargs(cancel_event: threading.Event | None) -> dict:
    """打包取消事件参数；None 时不透传关键字（兼容旧式测试伪造与外部直调）。"""
    return {"cancel_event": cancel_event} if cancel_event is not None else {}


def method_timeout(method: str) -> int:
    """方法档位的超时秒数（环境变量可覆盖）。"""
    env = os.environ.get(f"COF_DFT_TIMEOUT_{method.upper()}", "").strip()
    if env.isdigit():
        return int(env)
    return DEFAULT_TIMEOUT.get(method, 300)


def xtb_binary() -> Path | None:
    """定位 xtb 可执行文件；找不到返回 None（调用方降级中文报错）。"""
    exe = runtime_config.resource_root() / "vendor" / "xtb" / "bin" / "xtb.exe"
    return exe if exe.is_file() else None


def xtb_share_dir() -> Path:
    return runtime_config.resource_root() / "vendor" / "xtb" / "share" / "xtb"


def canonicalize_smiles(smiles: str) -> str | None:
    """RDKit 规范化 SMILES；无法解析返回 None。"""
    mol = Chem.MolFromSmiles(smiles.strip()) if smiles and smiles.strip() else None
    if mol is None:
        return None
    return Chem.MolToSmiles(mol)


def solvent_by_id(solvent_id: str) -> dict | None:
    """按 id 查内置溶剂；未找到返回 None。"""
    for s in SOLVENTS:
        if s["id"] == solvent_id:
            return s
    return None


def resolve_x(x_type: str, dimer_smiles: str, *, solvent_id: str | None = None,
              ald2_smiles: str | None = None, amine2_smiles: str | None = None,
              custom_smiles: str | None = None
              ) -> tuple[str, str, str]:
    """解析第三物质 X。

    Returns:
        (x_smiles_canonical, x_description_中文, x_cache_part)
        x_cache_part 用于缓存 key（形如 self_stack / solvent:toluene /
        other_dimer:<smiles> / custom:<smiles>）。

    Raises:
        DftError: 未知类型 / 缺参数 / SMILES 非法（中文原因）
    """
    if x_type == "self_stack":
        return dimer_smiles, "自身堆积（二聚体·二聚体）", "self_stack"
    if x_type == "solvent":
        if not (solvent_id or "").strip():
            raise DftError("选择「溶剂分子」时必须指定 solvent_id（内置溶剂 id）")
        s = solvent_by_id(solvent_id.strip())
        if s is None:
            raise DftError(
                f"未知溶剂：{solvent_id}（可用 {', '.join(x['id'] for x in SOLVENTS)}）")
        canon = canonicalize_smiles(s["smiles"])
        return canon, f"溶剂分子：{s['name_zh']}", f"solvent:{s['id']}"
    if x_type == "other_dimer":
        if not (ald2_smiles or "").strip() or not (amine2_smiles or "").strip():
            raise DftError("选择「另一组单体形成的二聚体」时必须提供"
                           " ald2_smiles 与 amine2_smiles")
        try:
            other = dimer_mod.make_dimer(ald2_smiles, amine2_smiles)
        except DimerError as exc:
            raise DftError(f"另一组单体无法形成二聚体：{exc}")
        return other["smiles"], "另一组单体缩合形成的二聚体", \
            f"other_dimer:{other['smiles']}"
    if x_type == "custom":
        if not (custom_smiles or "").strip():
            raise DftError("选择「自定义分子」时必须提供 custom_smiles")
        canon = canonicalize_smiles(custom_smiles)
        if canon is None:
            raise DftError(
                f"自定义分子的 SMILES 无法解析：{(custom_smiles or '')[:80]}")
        return canon, "自定义分子", f"custom:{canon}"
    raise DftError(
        f"未知的 X 类型：{x_type}（可选 {' / '.join(X_TYPES)}）")


# ---------------------------------------------------------------- 输出解析

_RE_ENERGY = re.compile(
    r"\|\s*TOTAL ENERGY\s+(-?\d+\.\d+(?:[eE][-+]?\d+)?)\s+Eh")
_RE_GAP = re.compile(r"HOMO-LUMO GAP\s+(\d+\.\d+(?:[eE][-+]?\d+)?)\s*eV")
_RE_DIPOLE_FULL = re.compile(
    r"full:\s+[-\d.eE+]+\s+[-\d.eE+]+\s+[-\d.eE+]+\s+([\d.eE+-]+)")


def parse_energy(stdout: str) -> float | None:
    """从 xtb 输出抓 TOTAL ENERGY（hartree）。"""
    m = _RE_ENERGY.search(stdout)
    return float(m.group(1)) if m else None


def parse_gap_ev(stdout: str) -> float | None:
    """HOMO-LUMO gap（eV）。GFN-FF 无轨道概念，输出中不存在 → None。"""
    m = _RE_GAP.search(stdout)
    return float(m.group(1)) if m else None


def parse_dipole_debye(stdout: str) -> float | None:
    """分子偶极矩模（Debye），取 'molecular dipole' 段 full: 行末列。"""
    idx = stdout.find("molecular dipole")
    if idx < 0:
        return None
    m = _RE_DIPOLE_FULL.search(stdout, idx)
    return float(m.group(1)) if m else None


# ---------------------------------------------------------------- 3D 构象生成

def _embed_mol(mol: Chem.Mol, n_confs: int = 1, seed: int = 42) -> Chem.Mol | None:
    """ETKDGv3 嵌入（返回加氢后的分子；失败返回 None）。"""
    mol_h = Chem.AddHs(mol)
    params = AllChem.ETKDGv3()
    params.randomSeed = seed
    params.numThreads = 0
    if n_confs > 1:
        params.pruneRmsThresh = 0.5
    try:
        cids = AllChem.EmbedMultipleConfs(mol_h, numConfs=n_confs, params=params)
    except Exception:
        cids = []
    if not cids:
        params.useRandomCoords = True
        try:
            cids = AllChem.EmbedMultipleConfs(mol_h, numConfs=n_confs, params=params)
        except Exception:
            cids = []
    if not cids:
        return None
    return mol_h


def _forcefield_energy(mol: Chem.Mol, conf_id: int, optimize: bool = True,
                       *, interfragment: bool = False,
                       ) -> float | None:
    """UFF 预优化并返回力场能量；UFF 不支持时回退 MMFF。均不可用返回 None。"""
    try:
        if optimize:
            AllChem.UFFOptimizeMolecule(mol, confId=conf_id, maxIters=500,
                                       ignoreInterfragInteractions=not interfragment)
        ff = AllChem.UFFGetMoleculeForceField(mol, confId=conf_id,
                                             ignoreInterfragInteractions=not interfragment)
        return float(ff.CalcEnergy())
    except Exception:
        pass
    try:
        if optimize:
            AllChem.MMFFOptimizeMolecule(mol, confId=conf_id, maxIters=500,
                                        ignoreInterfragInteractions=not interfragment)
        props = AllChem.MMFFGetMoleculeProperties(mol)
        ff = AllChem.MMFFGetMoleculeForceField(mol, props, confId=conf_id,
                                              ignoreInterfragInteractions=not interfragment)
        return float(ff.CalcEnergy())
    except Exception:
        return None


def embed_monomer_xyz(smiles: str) -> str:
    """单体 → ETKDG 3D + UFF 预优化 → xyz 文本。"""
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise DftError(f"SMILES 无法解析：{smiles[:80]}")
    mol_h = _embed_mol(mol)
    if mol_h is None:
        raise DftError("3D 构象生成失败：请检查单体结构是否合理（如价位/环张力）")
    _forcefield_energy(mol_h, 0)
    return Chem.MolToXYZBlock(mol_h, confId=0)


def _embed_one(smiles: str, seed: int = 42) -> Chem.Mol | None:
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    mol_h = _embed_mol(mol, seed=seed)
    if mol_h is None:
        return None
    _forcefield_energy(mol_h, 0)
    return mol_h


def _orientations(mol_a: Chem.Mol, mol_b: Chem.Mol, n: int, seed: int):
    """生成 n 个「B 相对 A」的取向：随机旋转 B + 沿随机方向平移到不重叠距离。

    直接 ETKDG 嵌入 dot-disconnected 复合物会把一个 fragment 嵌进另一个的
    环心/内部（实测苯·甲醛曾把甲醛碳嵌入苯环中心），xtb 优化后塌成"共价
    融合"的虚假结构。改为：两单体各自独立 3D 化，再把 B 平移到
    r_A + r_B + 2.6 Å（保守不重叠），交由力场/xtb 把它们拉近成结合复合物。
    """
    import numpy as np

    rng = np.random.default_rng(seed)
    pos_a = mol_a.GetConformer(0).GetPositions()
    cen_a = pos_a.mean(axis=0)
    r_a = float(np.linalg.norm(pos_a - cen_a, axis=1).max())
    pos_b0 = mol_b.GetConformer(0).GetPositions()
    cen_b = pos_b0.mean(axis=0)
    r_b = float(np.linalg.norm(pos_b0 - cen_b, axis=1).max())
    sep = r_a + r_b + 2.6  # Å，保证任意取向下不穿插

    out = []
    for _ in range(max(1, n)):
        # 随机旋转矩阵（均匀采样：随机轴 + 随机角）
        axis = rng.normal(size=3)
        axis /= np.linalg.norm(axis) + 1e-12
        theta = rng.uniform(0, 2 * np.pi)
        k = axis
        kx = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
        rot = (np.eye(3) + np.sin(theta) * kx
               + (1 - np.cos(theta)) * (kx @ kx))
        direction = rng.normal(size=3)
        direction /= np.linalg.norm(direction) + 1e-12
        new_b = (pos_b0 - cen_b) @ rot.T + cen_a + direction * sep
        out.append(new_b)
    return out


def _combined_with_b(mol_a: Chem.Mol, mol_b: Chem.Mol, pos_b) -> Chem.Mol:
    """合并两加氢分子，B 的构象坐标替换为 pos_b。"""
    import numpy as np
    from rdkit.Geometry import Point3D

    combined = Chem.CombineMols(mol_a, mol_b)
    # CombineMols 不拷贝 RingInfo，后续 UFF/写 xyz 会触发 RingInfo 未初始化告警
    combined.UpdatePropertyCache(strict=False)
    Chem.FastFindRings(combined)
    conf = combined.GetConformer(0)
    n_a = mol_a.GetNumAtoms()
    for i in range(mol_b.GetNumAtoms()):
        x, y, z = (float(v) for v in np.asarray(pos_b[i]))
        conf.SetAtomPosition(n_a + i, Point3D(x, y, z))
    return combined


def embed_complex_xyz(smiles_a: str, smiles_b: str,
                      n_orientations: int = 4, seed: int = 42) -> str:
    """两分子非共价复合物初猜 → 力场能量最低取向的 xyz。

    流程：两分子各自 ETKDG+UFF → B 多取向摆放（不重叠）→ 组合体 UFF 优化
    → 取力场能量最低者。对应方案 §3.4「多个初猜取向取最低能」。
    """
    mol_a = _embed_one(smiles_a, seed=seed)
    mol_b = _embed_one(smiles_b, seed=seed + 1)
    if mol_a is None or mol_b is None:
        raise DftError("SMILES 无法解析或 3D 化失败，无法构造复合物初猜")

    best_xyz, best_e = None, None
    for pos_b in _surface_poses(mol_a, mol_b, n_orientations, seed):
        combined = _combined_with_b(mol_a, mol_b, pos_b)
        e = _forcefield_energy(combined, 0, interfragment=True)
        if best_xyz is None or (e is not None and (best_e is None or e < best_e)):
            best_xyz = Chem.MolToXYZBlock(combined, confId=0)
            best_e = e if e is not None else best_e
    if best_xyz is None:
        raise DftError("复合物 3D 构象生成失败：两单体组合可能难以嵌入同一空间")
    return best_xyz


# ---------------------------------------------------- MC 取向采样（对标文献流程）

# 默认采样数（环境变量 COF_DFT_MC_SAMPLES 覆盖）；大体系自适应缩减
DEFAULT_MC_SAMPLES = 12
# MC 链长度随原子数缩减：UFF 单点在大体系上每步都要重建力场
_MC_STEPS_SMALL = 600
_MC_STEPS_LARGE = 260
_MC_LARGE_ATOMS = 50
# gfn2 单点复评的原子数上限（超过则用 GFN-FF 能量直接排名，省时）
_MC_SP_MAX_ATOMS = 60
MAX_RELAX_CANDIDATES = 3

# 卤键模板：卤素（客体 B）→ 给体原子（主体 A 的 N/O/S）目标距离（Å）
_HALOGENS = {9: 2.80, 17: 3.00, 35: 3.10, 53: 3.25}
_ACCEPTORS = {7, 8, 16}


def mc_sample_count(n_atoms_complex: int | None = None) -> int:
    """MC 取向采样数：环境变量 COF_DFT_MC_SAMPLES 覆盖默认 12；大体系自适应缩减。"""
    env = os.environ.get("COF_DFT_MC_SAMPLES", "").strip()
    n = int(env) if env.isdigit() and int(env) > 0 else DEFAULT_MC_SAMPLES
    if n_atoms_complex is not None and n_atoms_complex > _MC_LARGE_ATOMS:
        n = min(n, max(4, 360 // max(n_atoms_complex, 1)))
    return max(1, n)


def _rotation_aligning(src, dst):
    """把单位向量 src 旋转到单位向量 dst 的 3×3 旋转矩阵（Rodrigues）。"""
    import numpy as np

    src = np.asarray(src, float)
    dst = np.asarray(dst, float)
    src /= np.linalg.norm(src) + 1e-12
    dst /= np.linalg.norm(dst) + 1e-12
    v = np.cross(src, dst)
    c = float(np.dot(src, dst))
    if c < -0.999999:  # 反向：取任一垂直轴转 180°
        axis = np.cross(src, [1.0, 0, 0])
        if np.linalg.norm(axis) < 1e-6:
            axis = np.cross(src, [0.0, 1, 0])
        axis /= np.linalg.norm(axis)
        kx = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]],
                       [-axis[1], axis[0], 0]])
        return np.eye(3) + 2 * (kx @ kx)
    kx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + kx + (kx @ kx) * (1 / (1 + c))


def _largest_aromatic_ring(mol: Chem.Mol) -> tuple | None:
    """最大全芳环的原子索引元组；无芳环返回 None。"""
    rings = [r for r in mol.GetRingInfo().AtomRings()
             if len(r) >= 5 and all(mol.GetAtomWithIdx(i).GetIsAromatic() for i in r)]
    return max(rings, key=len) if rings else None


def _ring_frame(pos, ring_idx):
    """环心 + 单位法向量（由环上前三个不共线原子叉乘）。"""
    import numpy as np

    pts = np.asarray(pos)[list(ring_idx)]
    cen = pts.mean(axis=0)
    n = None
    for i in range(len(pts) - 2):
        v1 = pts[i + 1] - pts[0]
        v2 = pts[i + 2] - pts[0]
        n = np.cross(v1, v2)
        if np.linalg.norm(n) > 1e-6:
            break
    if n is None or np.linalg.norm(n) < 1e-6:
        n = np.array([0.0, 0, 1])
    return cen, n / (np.linalg.norm(n) + 1e-12)


def _axis_rotation(axis, radians: float):
    import numpy as np

    x, y, z = axis
    cross = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + np.sin(radians) * cross + (1 - np.cos(radians)) * (cross @ cross)


def _surface_poses(mol_a: Chem.Mol, mol_b: Chem.Mol, n: int, seed: int) -> list:
    """Approach individual sites along a ray until the first van der Waals contact."""
    import numpy as np

    rng = np.random.default_rng(seed)
    a = mol_a.GetConformer().GetPositions()
    b = mol_b.GetConformer().GetPositions()
    b -= b.mean(axis=0)
    centroid = a.mean(axis=0)
    table = Chem.GetPeriodicTable()
    radii_a = np.array([table.GetRvdw(atom.GetAtomicNum()) for atom in mol_a.GetAtoms()])
    radii_b = np.array([table.GetRvdw(atom.GetAtomicNum()) for atom in mol_b.GetAtoms()])
    contact_squared = (0.95 * (radii_a[:, None] + radii_b[None, :])) ** 2
    sites = [atom.GetIdx() for atom in mol_a.GetAtoms() if atom.GetAtomicNum() != 1]
    sites = rng.permutation(sites or list(range(len(a))))
    out = []
    for i in range(n):
        anchor = a[sites[i % len(sites)]]
        direction = anchor - centroid + rng.normal(0, 0.7, size=3)
        direction /= np.linalg.norm(direction)
        axis = rng.normal(size=3)
        axis /= np.linalg.norm(axis)
        spun = b @ _axis_rotation(axis, rng.uniform(0, 2 * np.pi)).T
        offset = a[:, None, :] - (spun + anchor)[None, :, :]
        projection = offset @ direction
        discriminant = contact_squared - ((offset ** 2).sum(axis=2) - projection ** 2)
        along_ray = discriminant >= 0
        distance = ((projection[along_ray] + np.sqrt(discriminant[along_ray])).max()
                    if along_ray.any() else projection.max())
        out.append(spun + anchor + max(0.0, float(distance)) * direction)
    return out


def _hydrogen_bond_poses(mol_a: Chem.Mol, mol_b: Chem.Mol) -> list[tuple]:
    import numpy as np

    def sites(mol):
        donors = [(atom.GetIdx(), neighbor.GetIdx()) for atom in mol.GetAtoms()
                  if atom.GetAtomicNum() in (7, 8) for neighbor in atom.GetNeighbors()
                  if neighbor.GetAtomicNum() == 1]
        acceptors = [match[0] for match in mol.GetSubstructMatches(Lipinski.HAcceptorSmarts)]
        if not acceptors and mol.GetNumAtoms() == 3 and mol.GetAtomWithIdx(0).GetAtomicNum() == 8:
            acceptors = [0]  # The Lipinski query excludes water.
        first = dict(reversed(donors))
        donors.sort(key=lambda pair: pair[1] != first[pair[0]])
        return donors[:4], acceptors[:4]

    def unit(vector):
        return vector / max(np.linalg.norm(vector), 1e-12)

    a = mol_a.GetConformer().GetPositions()
    b = mol_b.GetConformer().GetPositions()
    center_a, center_b = a.mean(axis=0), b.mean(axis=0)
    da, aa = sites(mol_a)
    db, ab = sites(mol_b)
    table = Chem.GetPeriodicTable()
    cov_a = np.array([table.GetRcovalent(atom.GetAtomicNum()) for atom in mol_a.GetAtoms()])
    cov_b = np.array([table.GetRcovalent(atom.GetAtomicNum()) for atom in mol_b.GetAtoms()])
    clearance = 1.20 * (cov_a[:, None] + cov_b[None, :])
    single: list[tuple[float, np.ndarray]] = []
    double: list[tuple[float, np.ndarray]] = []

    def keep(pool, pose, penalty=0.0):
        gap = float((np.linalg.norm(a[:, None] - pose[None, :], axis=2) - clearance).min())
        if gap >= 0:
            pool.append((penalty - min(gap, 0.35), pose))

    def place_single(relative, axis, align, origin):
        for distance in (1.85, 2.15):
            pivot = origin + distance * axis
            for angle in (0, 2 * np.pi / 3, 4 * np.pi / 3):
                keep(single, relative @ (_axis_rotation(axis, angle) @ align).T + pivot)

    for donor, hydrogen in da:
        axis = unit(a[hydrogen] - a[donor])
        for acceptor in ab:
            align = _rotation_aligning(b[acceptor] - center_b, -axis)
            place_single(b - b[acceptor], axis, align, a[hydrogen])

            # Fix A–H···B first. Locate B–H on the intersection of two spheres,
            # one about the B acceptor and one about the A acceptor.
            pivot = a[hydrogen] + 1.9 * axis
            for second_acceptor in aa:
                if second_acceptor == donor:
                    continue
                offset = a[second_acceptor] - pivot
                gap = np.linalg.norm(offset)
                if gap < 1e-6:
                    continue
                w = offset / gap
                perpendicular = unit(np.cross(w, np.eye(3)[np.argmin(np.abs(w))]))
                for second_donor, second_h in db:
                    if second_donor == acceptor:
                        continue
                    leg = b[second_h] - b[acceptor]
                    length = np.linalg.norm(leg)
                    if length < 1e-6:
                        continue
                    cosine = (gap ** 2 + length ** 2 - 1.9 ** 2) / (2 * gap * length)
                    if abs(cosine) > 1:
                        continue
                    for azimuth in np.linspace(0, 2 * np.pi, 8, endpoint=False):
                        target = cosine * w + np.sqrt(1 - cosine ** 2) * (_axis_rotation(w, azimuth) @ perpendicular)
                        align_leg = _rotation_aligning(leg, target)
                        for roll in np.linspace(0, 2 * np.pi, 6, endpoint=False):
                            pose = (b - b[acceptor]) @ (_axis_rotation(target, roll) @ align_leg).T + pivot
                            alignment = unit(pose[second_h] - pose[second_donor]) @ unit(a[second_acceptor] - pose[second_h])
                            if alignment >= 0.70:
                                keep(double, pose, 0.4 * (1 - alignment))

    for acceptor in aa:
        axis = unit(a[acceptor] - center_a)
        if np.linalg.norm(axis) < 1e-6:
            axis = np.array([1.0, 0.0, 0.0])
        for donor, hydrogen in db:
            align = _rotation_aligning(b[hydrogen] - b[donor], -axis)
            place_single(b - b[hydrogen], axis, align, a[acceptor])

    out = []
    for kind, pool in (("template_double_hbond", double), ("template_hbond", single)):
        picked = []
        for _, pose in sorted(pool, key=lambda item: item[0]):
            if all(np.sqrt(np.mean((pose - prior) ** 2)) > 0.4 for prior in picked):
                picked.append(pose)
                out.append((kind, pose))
            if len(picked) == 4:
                break
    return out


def _motif_templates(mol_a: Chem.Mol, mol_b: Chem.Mol) -> list[tuple]:
    """基序模板初猜（确定性，无随机）：返回 [(kind, pos_b), ...]。

    - π-π 平行错位堆叠：双方都有芳环时，B 环面平行 A 环面，环心距 3.4 Å、
      面内错位 1.6 Å（S66 苯二聚体 PD 几何量级）
    - T 型：B 环面垂直 A 环面，B 面内轴指向 A 环心，环心距 4.9 Å
    - 卤键：B 含 Cl/Br/I 且 A 含 N/O/S 时，C–X σ 空穴轴指向给体原子，
      X···给体 3.0–3.3 Å（PBDEs 与三嗪/甲氧基位点的核心相互作用）
    """
    import numpy as np

    pos_a = mol_a.GetConformer(0).GetPositions()
    cen_a = pos_a.mean(axis=0)
    pos_b0 = mol_b.GetConformer(0).GetPositions()
    cen_b0 = pos_b0.mean(axis=0)
    out: list[tuple] = []

    ring_a = _largest_aromatic_ring(mol_a)
    ring_b = _largest_aromatic_ring(mol_b)
    if ring_a is not None and ring_b is not None:
        cen_ra, n_a = _ring_frame(pos_a, ring_a)
        cen_rb, n_b = _ring_frame(pos_b0, ring_b)
        in_plane = np.cross(n_a, np.array([1.0, 0, 0]))
        if np.linalg.norm(in_plane) < 1e-6:
            in_plane = np.cross(n_a, np.array([0.0, 1, 0]))
        in_plane /= np.linalg.norm(in_plane) + 1e-12

        # π-π 平行错位堆叠（两个错位方向各一个）
        r_align = _rotation_aligning(n_b, n_a)
        for side, lat, turn in ((1, 1.6, 0), (1, -1.6, np.pi / 3), (-1, 1.6, np.pi / 2)):
            target = cen_ra + side * n_a * 3.4 + in_plane * lat
            rot = (pos_b0 - cen_b0) @ (_axis_rotation(n_a, turn) @ r_align).T
            ring_c = rot[list(ring_b)].mean(axis=0)
            out.append(("template_pi_stack", rot + (target - ring_c),
                        side * n_a))

        # T 型：B 面内轴 → A 法向，B 法向 ⊥ A 法向，环心距 4.9 Å
        rb_pts = np.asarray(pos_b0)[list(ring_b)]
        u_b = rb_pts[1] - rb_pts[0]
        u_b /= np.linalg.norm(u_b) + 1e-12
        # 目标：B 面内轴沿 n_a（指向 A 环心方向），B 法向沿 in_plane
        m_src = np.column_stack([u_b, n_b, np.cross(u_b, n_b)])
        m_dst = np.column_stack([n_a, in_plane, np.cross(n_a, in_plane)])
        r_t = m_dst @ np.linalg.inv(m_src)
        target = cen_ra + n_a * 4.9
        rot = (pos_b0 - cen_b0) @ r_t.T
        ring_c = rot[list(ring_b)].mean(axis=0)
        out.append(("template_t_shape", rot + (target - ring_c),
                    np.array(n_a)))

    # 卤键模板：客体 B 的 C–X σ 空穴指向主体 A 的 N/O/S 给体
    hal_idx = [a.GetIdx() for a in mol_b.GetAtoms()
               if a.GetAtomicNum() in _HALOGENS][:3]
    acc_idx = [a.GetIdx() for a in mol_a.GetAtoms()
               if a.GetAtomicNum() in _ACCEPTORS]
    # 给体按离 A 质心距离均匀挑最多 4 个，避免模板挤在同一侧
    if acc_idx:
        acc_sorted = sorted(
            acc_idx,
            key=lambda i: float(np.linalg.norm(pos_a[i] - cen_a)))
        step = max(1, len(acc_sorted) // 4)
        acc_pick = acc_sorted[::step][:4]
    else:
        acc_pick = []

    def _lone_pair_dir(ia: int):
        """给体孤对电子方向 ≈ 其所有键方向的反向角平分线（环内 O/N 不外挤）。"""
        nb_vecs = []
        for nb in mol_a.GetAtomWithIdx(int(ia)).GetNeighbors():
            v = pos_a[nb.GetIdx()] - pos_a[ia]
            nrm = np.linalg.norm(v)
            if nrm > 1e-6:
                nb_vecs.append(v / nrm)
        if not nb_vecs:
            u0 = pos_a[ia] - cen_a
            return u0 / (np.linalg.norm(u0) + 1e-12)
        s = np.sum(nb_vecs, axis=0)
        if np.linalg.norm(s) < 0.3:  # 键方向近对称（如三键 N）：退化为质心外向
            u0 = pos_a[ia] - cen_a
            return u0 / (np.linalg.norm(u0) + 1e-12)
        return -s / np.linalg.norm(s)

    for ix in hal_idx:
        x_atom = mol_b.GetAtomWithIdx(ix)
        d_xb = _HALOGENS[x_atom.GetAtomicNum()]
        neighbors = [nb for nb in x_atom.GetNeighbors()
                     if nb.GetAtomicNum() == 6]
        if not neighbors:
            continue
        ic = neighbors[0].GetIdx()
        v_local = pos_b0[ix] - pos_b0[ic]  # C → X 方向（σ 空穴外向）
        for ia in acc_pick:
            p_acc = pos_a[ia]
            u = _lone_pair_dir(ia)
            # 给体···X–C 线形：C 必须在 X 的远侧（X 尖端朝向给体），
            # 故 C→X 方向对齐 -u（对齐 +u 会把取代基的环扣进主体骨架）
            r_xb = _rotation_aligning(v_local, -u)
            pivot = p_acc + u * d_xb
            rot = (pos_b0 - pos_b0[ix]) @ r_xb.T + pivot
            # 绕键轴（u，过 pivot）滚转采样 12 个角度，取最小接触最大者——
            # 单纯对齐键轴时 B 的环面可能恰好插进 A 的骨架
            best_rot, best_clear = rot, -1.0
            for deg in range(0, 360, 30):
                th = np.radians(deg)
                kx = np.array([[0, -u[2], u[1]], [u[2], 0, -u[0]],
                               [-u[1], u[0], 0]])
                roll = (np.eye(3) + np.sin(th) * kx
                        + (1 - np.cos(th)) * (kx @ kx))
                cand = (rot - pivot) @ roll.T + pivot
                diff = cand[:, None, :] - pos_a[None, :, :]
                dmin = float(np.sqrt((diff ** 2).sum(-1)).min())
                if dmin > best_clear:
                    best_rot, best_clear = cand, dmin
            out.append(("template_halogen", best_rot, np.array(u)))

    # 防穿插：模板几何若有过近接触（<1.6 Å），沿各模板自身的外推方向拉开
    # （卤键沿给体→X 键轴外推，保持 X···给体共线；π 模板沿环法向）
    cleaned = []
    for kind, pos_b, push in out:
        pos_b = np.asarray(pos_b, float)
        for _ in range(12):
            diff = pos_b[:, None, :] - pos_a[None, :, :]
            dmin = float(np.sqrt((diff ** 2).sum(-1)).min())
            if dmin >= 1.6:
                break
            pos_b = pos_b + push * 0.4
        cleaned.append((kind, pos_b))
    return _hydrogen_bond_poses(mol_a, mol_b) + cleaned


def _uff_single_point(mol: Chem.Mol) -> float | None:
    """组合体 UFF 单点能量（不优化）；不可用返回 None。"""
    return _forcefield_energy(mol, 0, optimize=False, interfragment=True)


def _mc_orientations(mol_a: Chem.Mol, mol_b: Chem.Mol, n_out: int, seed: int
                     ) -> list:
    """Metropolis Monte Carlo 刚体取向采样（对标 COMPASS+MC 文献流程的 UFF 版）。

    A 固定，B 作刚体随机平移/旋转；UFF 单点能量 + Metropolis 接受准则
    （kT 从 8 → 1.2 kcal/mol 几何退火）；快照经 max-min 多样化挑选 n_out 个。
    返回 [pos_b(np 数组), ...]；UFF 不可用返回 []。
    """
    import numpy as np

    rng = np.random.default_rng(seed)
    pos_a = mol_a.GetConformer(0).GetPositions()
    cen_a = pos_a.mean(axis=0)
    r_a = float(np.linalg.norm(pos_a - cen_a, axis=1).max())
    pos_b0 = mol_b.GetConformer(0).GetPositions()
    cen_b0 = pos_b0.mean(axis=0)
    r_b = float(np.linalg.norm(pos_b0 - cen_b0, axis=1).max())
    n_atoms = mol_a.GetNumAtoms() + mol_b.GetNumAtoms()
    steps = _MC_STEPS_SMALL if n_atoms <= _MC_LARGE_ATOMS else _MC_STEPS_LARGE
    max_sep = r_a + r_b + 4.0

    combined = Chem.CombineMols(mol_a, mol_b)
    combined.UpdatePropertyCache(strict=False)
    Chem.FastFindRings(combined)
    conf = combined.GetConformer(0)
    n_a = mol_a.GetNumAtoms()

    from rdkit.Geometry import Point3D

    def energy_of(pos_b) -> float | None:
        for i in range(mol_b.GetNumAtoms()):
            x, y, z = (float(v) for v in pos_b[i])
            conf.SetAtomPosition(n_a + i, Point3D(x, y, z))
        return _uff_single_point(combined)

    # 初始态：随机取向（与 _orientations 同口径，保证不重叠出发）
    cur = _surface_poses(mol_a, mol_b, 1, seed)[0]
    e_cur = energy_of(cur)
    if e_cur is None:
        return []

    burn = steps // 5
    snapshots: list = []
    for step in range(steps):
        # 几何退火：kT 8.0 → 1.2 kcal/mol
        kt = 8.0 * (1.2 / 8.0) ** (step / max(steps - 1, 1))
        # 提案：随机轴小角旋转 + 各向同性小步平移
        axis = rng.normal(size=3)
        axis /= np.linalg.norm(axis) + 1e-12
        theta = float(rng.normal(0, np.radians(25)))
        kx = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]],
                       [-axis[1], axis[0], 0]])
        rot = (np.eye(3) + np.sin(theta) * kx + (1 - np.cos(theta)) * (kx @ kx))
        cen_cur = cur.mean(axis=0)
        prop = (cur - cen_cur) @ rot.T + cen_cur + rng.normal(0, 0.8, size=3)
        # 约束：B 质心不许飘离（> max_sep 时按比例拉回）
        cen_prop = prop.mean(axis=0)
        d_cen = float(np.linalg.norm(cen_prop - cen_a))
        if d_cen > max_sep:
            prop = prop + (cen_a - cen_prop) * (1 - max_sep / d_cen)
        e_prop = energy_of(prop)
        if e_prop is None:
            continue
        d_e = e_prop - e_cur
        if d_e <= 0 or rng.random() < float(np.exp(-min(d_e / kt, 50))):
            cur, e_cur = prop, e_prop
        if step >= burn and (step - burn) % 5 == 0:
            snapshots.append(cur.copy())

    if not snapshots:
        return [cur]
    # max-min 多样化：特征 = [质心方向(3), 质心距, 惯性主轴(3)]
    def feat(p):
        c = p.mean(axis=0)
        off = c - cen_a
        d = float(np.linalg.norm(off))
        u = off / (d + 1e-12)
        cov = (p - c).T @ (p - c)
        _, vecs = np.linalg.eigh(cov)
        axis = vecs[:, -1]
        axis = axis if axis[0] >= 0 else -axis  # 符号固定，便于比较
        return np.concatenate([u * 2.0, [d / 5.0], axis])

    feats = [feat(p) for p in snapshots]
    picked = [int(np.argmin([np.sum((s - cen_a) ** 2) for s in
                             [p.mean(axis=0) for p in snapshots]]))]
    while len(picked) < min(n_out, len(snapshots)):
        dmin = []
        for i, f in enumerate(feats):
            if i in picked:
                dmin.append(-1.0)
            else:
                dmin.append(min(float(np.sum((f - feats[j]) ** 2))
                                for j in picked))
        picked.append(int(np.argmax(dmin)))
    return [snapshots[i] for i in picked]


def _alternate_conformer(reference: Chem.Mol, seed: int) -> Chem.Mol | None:
    """Return one low-force-field-energy conformer distinct in heavy-atom geometry."""
    mol = Chem.RemoveHs(reference)
    if Lipinski.NumRotatableBonds(mol) < 2:
        return None
    embedded = _embed_mol(mol, n_confs=5, seed=seed)
    if embedded is None:
        return None
    ranks = []
    for conformer in embedded.GetConformers():
        cid = conformer.GetId()
        energy = _forcefield_energy(embedded, cid)
        ranks.append((energy if energy is not None else float("inf"), cid))
    heavy = Chem.RemoveHs(embedded)
    for _, cid in sorted(ranks):
        if AllChem.AlignMol(heavy, mol, prbCid=cid) >= 0.40:
            alternative = Chem.Mol(embedded)
            alternative.RemoveAllConformers()
            alternative.AddConformer(embedded.GetConformer(cid), assignId=True)
            return alternative
    return None


def sample_complex_orientations(smiles_a: str, smiles_b: str,
                                n_samples: int | None = None,
                                seed: int = 42) -> list[dict]:
    """Sample contacts and reserve part of the budget for flexible fragments."""
    mol_a = _embed_one(smiles_a, seed=seed)
    mol_b = _embed_one(smiles_b, seed=seed + 1)
    if mol_a is None or mol_b is None:
        raise DftError("SMILES 无法解析或 3D 化失败，无法构造复合物初猜")
    n_atoms = mol_a.GetNumAtoms() + mol_b.GetNumAtoms()
    n_total = n_samples if n_samples and n_samples > 0 else mc_sample_count(n_atoms)

    groups: dict[str, list] = {}
    for kind, pose in _motif_templates(mol_a, mol_b):
        groups.setdefault(kind, []).append(pose)
    groups["surface"] = _surface_poses(mol_a, mol_b, max(1, n_total // 4), seed + 13)
    if n_total > 2:
        groups["mc"] = _mc_orientations(mol_a, mol_b, max(1, n_total // 4), seed + 7)
    # Round robin keeps one family of templates from using the whole budget.
    cands = [(kind, poses[rank]) for rank in range(max(map(len, groups.values())))
             for kind, poses in groups.items() if rank < len(poses)][:n_total]
    cands.extend(("surface", pose) for pose in
                 _surface_poses(mol_a, mol_b, n_total - len(cands), seed + 19))

    poses = [(kind, mol_a, mol_b, pos_b) for kind, pos_b in cands]
    if n_total >= 5:
        variants = []
        a_alt = _alternate_conformer(mol_a, seed + 29)
        b_alt = _alternate_conformer(mol_b, seed + 31)
        for a, b in ((a_alt, mol_b), (mol_a, b_alt)):
            if a is None or b is None:
                continue
            templates = _motif_templates(a, b)
            pos_b = templates[0][1] if templates else _surface_poses(a, b, 1, seed + 37)[0]
            variants.append(("internal_conformer", a, b, pos_b))
        if variants:
            poses[-len(variants):] = variants

    out: list[dict] = []
    for kind, a, b, pos_b in poses:
        combined = _combined_with_b(a, b, pos_b)
        out.append({"kind": kind, "xyz": Chem.MolToXYZBlock(combined, confId=0),
                    "uff_e": _uff_single_point(combined)})
    if not out:
        raise DftError("复合物 3D 构象生成失败：两单体组合可能难以嵌入同一空间")
    return out


# ---------------------------------------------------------------- xtb 子进程

def _check_elements(mol: Chem.Mol) -> None:
    for atom in mol.GetAtoms():
        z = atom.GetAtomicNum()
        if z > _XTB_MAX_Z:
            raise DftError(
                f"单体包含 xTB 不支持的元素 {atom.GetSymbol()}（Z={z}），"
                f"当前引擎仅覆盖 Z≤{_XTB_MAX_Z}")


def fragment_atom_counts(smiles_a: str, smiles_b: str, xyz: str | None = None) -> tuple[int, int]:
    """The application submits each fragment as neutral and closed-shell."""
    counts = []
    for smiles in (smiles_a, smiles_b):
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            raise DftError("无法解析复合物的片段 SMILES")
        if len(Chem.GetMolFrags(mol)) != 1:
            raise DftError("主体与客体各需为一个连通分子")
        if Chem.GetFormalCharge(mol) or any(atom.GetNumRadicalElectrons() for atom in mol.GetAtoms()):
            raise DftError("当前计算支持中性闭壳层片段，请核对电荷和自由基")
        counts.append(Chem.AddHs(mol).GetNumAtoms())
    if xyz is not None:
        try:
            geometry.match_fragments(xyz, smiles_a, smiles_b)
            geometry.inspect_complex(xyz, xyz, counts[0])
        except ValueError as exc:
            raise DftError(f"外部初猜几何无效：{exc}") from exc
    return counts[0], counts[1]


def _classify_failure(stdout: str, stderr: str, returncode: int | None) -> str:
    """把 xtb 失败输出归类成中文原因。"""
    blob = f"{stdout}\n{stderr}".lower()
    if "element" in blob and ("no parameters" in blob or "not parametrized" in blob):
        return "包含 xTB 未参数化的元素，无法计算"
    if "normal termination" not in blob:
        if returncode is not None and returncode < 0:
            return f"计算进程异常终止（信号 {-returncode}）"
        return "几何优化未收敛或计算中途失败（可尝试改用「快速」档位重试）"
    return f"xtb 退出码 {returncode}，未得到有效能量"


def _terminate_subprocess(proc: subprocess.Popen) -> None:
    """尽力终止并回收子进程（取消/超时共用）。"""
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.communicate(timeout=10)
    except Exception:
        pass


def _run_xtb(xyz_block: str, args: list[str], cwd: Path, timeout: int,
             opt: bool = True,
             cancel_event: threading.Event | None = None
             ) -> tuple[str, str | None]:
    """在 cwd 下跑一次 xtb（opt=True 几何优化；False 单点）。

    cancel_event：任务取消事件，置位后尽快杀掉子进程并抛 JobCancelledError。

    Returns:
        (stdout 全文, xtbopt.xyz 内容或 None；单点模式恒为 None)
    """
    exe = xtb_binary()
    if exe is None:
        raise DftError("未安装计算引擎：未找到 xtb 二进制（vendor/xtb/bin/xtb.exe），"
                       "无法执行量子化学计算")

    try:
        atom_count = len(geometry.read_xyz(xyz_block)[0])
    except ValueError as exc:
        raise DftError(f"xTB 初始几何无效：{exc}") from exc
    optimize_geometry = opt and atom_count > 1

    cwd.mkdir(parents=True, exist_ok=True)
    input_path = cwd / "input.xyz"
    input_path.write_text(xyz_block, encoding="utf-8")

    env = os.environ.copy()
    env["XTBPATH"] = str(xtb_share_dir())
    env.setdefault("OMP_NUM_THREADS", "4")
    env.setdefault("OMP_STACKSIZE", "1G")

    cmd = [str(exe), "input.xyz", *(["--opt"] if optimize_geometry else []), *args]
    creationflags = 0
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(cwd), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, errors="replace",
            creationflags=creationflags)
    except FileNotFoundError:
        raise DftError("未安装计算引擎：xtb 二进制无法执行，请检查 vendor/xtb 是否完整")
    except OSError as exc:
        raise DftError(f"计算引擎启动失败：{exc}")

    # 轮询等待：0.5s 一跳，兼顾取消响应（取消/超时强杀并明确归类）
    started = time.monotonic()
    while True:
        if cancel_event is not None and cancel_event.is_set():
            _terminate_subprocess(proc)
            raise JobCancelledError("任务已取消")
        try:
            stdout, stderr = proc.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if time.monotonic() - started > timeout:
                _terminate_subprocess(proc)
                raise DftError(
                    f"计算超时（超过 {timeout} 秒仍未完成）：体系可能过大或优化不收敛，"
                    "可改用「快速」档位或简化单体")

    stdout = stdout or ""
    stderr = stderr or ""
    # 注意：xtb 的 "normal termination of xtb" 打在 stderr，能量等在 stdout
    output = f"{stdout}\n{stderr}".lower()
    if proc.returncode != 0 or "normal termination of xtb" not in output:
        raise DftError(_classify_failure(stdout, stderr, proc.returncode))
    if not optimize_geometry:
        return stdout, xyz_block if opt else None
    if ("geometry optimization converged" not in output
            or "failed to converge geometry optimization" in output
            or (cwd / "NOT_CONVERGED").is_file()):
        raise DftError("xTB 几何优化未收敛，可尝试其他初猜或检查片段接触")
    try:
        opt_xyz = (cwd / "xtbopt.xyz").read_text(encoding="utf-8")
        geometry.validate_atom_order(xyz_block, opt_xyz)
    except (OSError, ValueError) as exc:
        raise DftError(f"xTB 未返回有效的优化后几何：{exc}") from exc
    return stdout, opt_xyz


def screen_complex_xtb(smiles_a: str, smiles_b: str, workdir: Path,
                       n_samples: int | None = None, seed: int = 42,
                       on_stage=None,
                       cancel_event: threading.Event | None = None) -> dict:
    """Loosely relax poses and shortlist distinct contacts at one energy level."""
    import numpy as np

    def stage(hint: str) -> None:
        if on_stage is not None:
            try:
                on_stage(hint)
            except Exception:
                pass

    candidates = sample_complex_orientations(smiles_a, smiles_b,
                                             n_samples=n_samples, seed=seed)
    n_a, _ = fragment_atom_counts(smiles_a, smiles_b)
    n_atoms = _xyz_atom_count(candidates[0]["xyz"])
    use_sp = n_atoms <= _MC_SP_MAX_ATOMS
    screen_level = "gfn2sp" if use_sp else "gfnff"
    stage(f"取向采样完成（{len(candidates)} 个初猜），"
          "正在逐一快速筛选…")

    trials: list[dict] = []
    ranked: list[dict] = []
    ff_args = ["loose", *METHODS["gfnff"]["args"]]
    g2_args = METHODS["gfn2"]["args"]
    t_ff = method_timeout("gfnff")
    t_g2 = method_timeout("gfn2")
    for i, cand in enumerate(candidates):
        t0 = time.time()
        wd = workdir / f"cand_{i:02d}_{cand['kind']}"
        identity = {"id": f"pose-{i + 1}", "kind": cand["kind"]}
        try:
            out_ff, xyz_ff = _run_xtb(cand["xyz"], ff_args, wd / "gfnff", t_ff,
                                      **_cancel_kwargs(cancel_event))
            e_ff = parse_energy(out_ff)
            if e_ff is None or xyz_ff is None:
                raise DftError("GFN-FF 未给出有效能量或几何")
            quality = geometry.inspect_complex(cand["xyz"], xyz_ff, n_a)
            e_rank = e_ff
            if use_sp:
                out_sp, _ = _run_xtb(xyz_ff, g2_args, wd / "gfn2sp", t_g2,
                                     opt=False, **_cancel_kwargs(cancel_event))
                e_rank = parse_energy(out_sp)
                if e_rank is None:
                    raise DftError("GFN2 单点未给出能量")
        except JobCancelledError:
            raise
        except (DftError, ValueError) as exc:
            trials.append({**identity, "error": str(exc)[:200],
                           "elapsed_sec": round(time.time() - t0, 1)})
            continue
        trials.append({**identity, "e_rank_hartree": e_rank, **quality,
                       "elapsed_sec": round(time.time() - t0, 1)})
        ranked.append({**identity, "xyz": xyz_ff, "initial_xyz": cand["xyz"],
                       "e_rank_hartree": e_rank, **quality})
    if not ranked:
        raise DftError(f"取向筛选全部失败：{trials[0]['error']}")
    ranked.sort(key=lambda item: (item["contact"] == "separated", item["e_rank_hartree"]))
    selected, fingerprints = [], []
    for candidate in ranked:
        distances = np.sort(geometry.contact_distances(candidate["xyz"], n_a), axis=None)
        if any(np.sqrt(np.mean((distances - prior) ** 2)) < 0.35 for prior in fingerprints):
            continue
        selected.append(candidate)
        fingerprints.append(distances)
        if len(selected) == MAX_RELAX_CANDIDATES:
            break
    best = selected[0]
    stage(f"取向筛选完成，保留 {len(selected)} 个不同构型进入精修")
    return {"best_xyz": best["xyz"], "best_kind": best["kind"],
            "screen_level": screen_level, "n_samples": len(candidates),
            "trials": trials, "candidates": selected}


# ---------------------------------------------------------------- 主管线

def _xyz_atom_count(xyz_block: str) -> int:
    """xyz 文本第一行的原子数；解析失败返回 0。"""
    try:
        return int(xyz_block.strip().splitlines()[0])
    except Exception:
        return 0


def atom_count_with_h(smiles: str) -> int | None:
    """SMILES 的含氢总原子数（与嵌入 xyz 的真实原子数同口径）；解析失败返回 None。"""
    try:
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            return None
        return Chem.AddHs(mol).GetNumAtoms()
    except Exception:
        return None


def _use_mc_screening(method: str, n_samples: int | None) -> bool:
    """gfn2 档默认走 MC 采样 + xTB 筛选；n_samples=1 显式回到旧单取向口径。"""
    if method != "gfn2":
        return False
    if n_samples is not None:
        return n_samples > 1
    return mc_sample_count() > 1


def _fragment_ranges(n_a: int, n_total: int) -> dict:
    """复合物 xyz 中两个片段的原子序区间（0 基、左闭右开）。

    复合物拼接顺序固定为先主体（二聚体 / 分子 A）后客体（X / 分子 B），
    xtb 优化不改变原子顺序，故该区间对优化后几何同样有效。
    """
    return {"a": [0, n_a], "b": [n_a, n_total]}


def relax_complex(smiles_a: str, smiles_b: str, method: str, workdir: Path,
                  *, n_a: int, n_samples: int | None, complex_xyz: str | None,
                  on_stage, cancel_event: threading.Event | None = None) -> tuple[str, str, dict, dict | None]:
    """Run final xTB relaxation on each shortlisted pose at the same method."""
    sampling = None
    if complex_xyz is not None:
        origin = "external"
        initial = complex_xyz
    elif _use_mc_screening(method, n_samples):
        origin = "sampled"
        info = screen_complex_xtb(smiles_a, smiles_b, workdir / "screen", n_samples=n_samples,
                                  on_stage=on_stage, **_cancel_kwargs(cancel_event))
        candidates = info["candidates"]
        sampling = {key: info[key] for key in ("n_samples", "best_kind", "screen_level", "trials")}
    else:
        origin = "single_guess"
        initial = embed_complex_xyz(smiles_a, smiles_b)
    if sampling is None:
        candidates = [{"id": "pose-1", "kind": origin, "xyz": initial, "initial_xyz": initial}]

    completed, attempts = [], []
    args = METHODS[method]["args"]
    timeout = method_timeout(method)
    for i, candidate in enumerate(candidates, 1):
        attempt = {"id": candidate["id"], "kind": candidate["kind"]}
        attempts.append(attempt)
        on_stage(f"正在优化复合物几何（{i}/{len(candidates)}）…")
        directory = workdir / "complex"
        if len(candidates) > 1:
            directory = workdir / candidate["id"] / "complex"
        try:
            stdout, final = _run_xtb(candidate["xyz"], args, directory, timeout,
                                     **_cancel_kwargs(cancel_event))
            energy = parse_energy(stdout)
            if energy is None:
                raise DftError("xTB 输出中未找到总能量")
            if final is None:
                raise DftError("xTB 未给出有效的复合物几何")
            quality = geometry.inspect_complex(candidate["initial_xyz"], final, n_a)
        except JobCancelledError:
            raise
        except (DftError, ValueError) as exc:
            attempt.update(status="failed", error=str(exc))
            continue
        attempt.update(status="converged", e_hartree=energy, xyz=final,
                       initial_xyz=candidate["initial_xyz"], **quality)
        completed.append((attempt, candidate, stdout, final, quality))
    if not completed:
        raise DftError(f"复合物几何优化全部失败（{len(attempts)} 个初猜）：{attempts[0]['error']}")
    attempt, candidate, stdout, final, quality = min(
        completed, key=lambda item: (item[0]["contact"] == "separated", item[0]["e_hartree"]))
    provenance = {"source": origin, "initial_xyz": candidate["initial_xyz"],
                  "level": method, "status": "converged", "selected_pose": attempt["id"], **quality}
    if sampling is not None:
        sampling.update(best_kind=candidate["kind"], relaxation_method=method, relaxations=attempts)
    return stdout, final, provenance, sampling


def compute_binding(ald_smiles: str, amine_smiles: str, method: str = "gfn2",
                    x_type: str = "self_stack",
                    solvent_id: str | None = None,
                    ald2_smiles: str | None = None,
                    amine2_smiles: str | None = None,
                    custom_smiles: str | None = None,
                    on_stage=None, jobs_root: Path | None = None,
                    n_samples: int | None = None,
                    complex_xyz: str | None = None,
                    cancel_event: threading.Event | None = None) -> dict:
    """计算「缩合二聚体 D 与第三物质 X」的结合能与量化描述符。

    流程：醛/胺单体 → 亚胺缩合二聚体 D（dimer.make_dimer）→ 解析 X
    → D / X / D·X 复合物各自 xtb --opt → E_bind = E(D·X) − E(D) − E(X)。

    Args:
        ald_smiles/amine_smiles: 醛/胺单体 SMILES（内部做 RDKit 规范化）
        method: "gfnff" | "gfn2"
        x_type: "self_stack"（默认）| "solvent" | "other_dimer" | "custom"
        solvent_id / ald2_smiles / amine2_smiles / custom_smiles:
            各 x_type 对应的补充参数
        on_stage: 可选回调 on_stage(hint: str)，用于任务进度提示
        jobs_root: 任务临时目录根（默认 user_data_root()/dft_jobs）
        complex_xyz: 可选，外部提供的 D·X 复合物初猜 xyz（手动摆放/构象采样
            产物）；提供时跳过取向采样与自动初猜，直接进入 xTB 优化。
            原子顺序须为二聚体在前、X 在后。

    Returns:
        结果 dict（二聚体 SMILES / X 描述 / 能量 / gap / 偶极矩 /
        复合物优化后 xyz / 耗时）；smiles_a/smiles_b 保留为规范化醛/胺单体
        （供收藏联动等下游兼容使用）。

    Raises:
        DftError: 任何一步失败（message 为中文原因）
    """
    if method not in METHODS:
        raise DftError(f"未知方法档位：{method}（可选 gfnff / gfn2）")

    canon_ald = canonicalize_smiles(ald_smiles)
    canon_amine = canonicalize_smiles(amine_smiles)
    if canon_ald is None:
        raise DftError(f"醛单体的 SMILES 无法解析：{(ald_smiles or '')[:80]}")
    if canon_amine is None:
        raise DftError(f"胺单体的 SMILES 无法解析：{(amine_smiles or '')[:80]}")
    for canon in (canon_ald, canon_amine):
        mol = Chem.MolFromSmiles(canon)
        if mol is not None:
            _check_elements(mol)

    if xtb_binary() is None:
        raise DftError("未安装计算引擎：未找到 xtb 二进制（vendor/xtb/bin/xtb.exe），"
                       "无法执行量子化学计算")

    def stage(hint: str) -> None:
        if on_stage is not None:
            try:
                on_stage(hint)
            except Exception:
                pass

    # 1. 缩合二聚体
    stage("正在生成缩合二聚体（醛 + 胺 → 亚胺）…")
    try:
        dim = dimer_mod.make_dimer(canon_ald, canon_amine)
    except DimerError as exc:
        raise DftError(f"二聚体生成失败：{exc}")
    dimer_smiles = dim["smiles"]

    # 2. 解析第三物质 X
    x_smiles, x_description, x_cache_part = resolve_x(
        x_type, dimer_smiles, solvent_id=solvent_id,
        ald2_smiles=ald2_smiles, amine2_smiles=amine2_smiles,
        custom_smiles=custom_smiles)
    mol_x = Chem.MolFromSmiles(x_smiles)
    if mol_x is not None:
        _check_elements(mol_x)
    n_d, n_x = fragment_atom_counts(dimer_smiles, x_smiles, complex_xyz)
    n_atoms = n_d + n_x

    if jobs_root is None:
        jobs_root = runtime_config.user_data_root() / "dft_jobs"
    tag = hashlib.sha1(
        f"{dimer_smiles}|{x_cache_part}|{method}|{time.time_ns()}".encode()
    ).hexdigest()[:12]
    job_dir = Path(tempfile.mkdtemp(prefix=f"dft_{tag}_", dir=_ensure_dir(jobs_root)))

    timeout = method_timeout(method)
    args = METHODS[method]["args"]
    started = time.time()

    try:
        stage("正在生成二聚体的 3D 构象…")
        xyz_d = embed_monomer_xyz(dimer_smiles)
        stage("正在优化二聚体几何…")
        out_d, _ = _run_xtb(xyz_d, args, job_dir / "dimer", timeout,
                            **_cancel_kwargs(cancel_event))

        if x_smiles == dimer_smiles:
            # 自身堆积：X 即 D，能量与描述符直接复用（省一次 xtb）
            stage("X 为二聚体自身（自身堆积），复用二聚体计算结果…")
            out_x = out_d
        else:
            stage("正在生成 X 的 3D 构象…")
            xyz_x = embed_monomer_xyz(x_smiles)
            stage("正在优化 X 几何…")
            out_x, _ = _run_xtb(xyz_x, args, job_dir / "x", timeout,
                                **_cancel_kwargs(cancel_event))

        stage("正在构造 D·X 复合物初猜…")
        if n_atoms > LARGE_SYSTEM_ATOMS:
            stage(f"体系较大（复合物 {n_atoms} 个原子），预计耗时较长，请耐心等待…")
        out_c, opt_xyz, geo, sampling = relax_complex(
            dimer_smiles, x_smiles, method, job_dir, n_a=n_d, n_samples=n_samples,
            complex_xyz=complex_xyz, on_stage=stage, cancel_event=cancel_event)

        stage("正在解析计算结果…")
        e_d, e_x, e_c = (parse_energy(out_d), parse_energy(out_x),
                         parse_energy(out_c))
        if e_d is None or e_x is None or e_c is None:
            raise DftError("xtb 输出中未找到总能量（TOTAL ENERGY），无法计算结合能")
        e_bind = e_c - e_d - e_x

        return {
            "mode": "dimer",
            "smiles_a": canon_ald,
            "smiles_b": canon_amine,
            "dimer_smiles": dimer_smiles,
            "dimer_multi_site": bool(dim.get("multi_site")),
            "dimer_note": dim.get("note"),
            "x_type": x_type,
            "x_smiles": x_smiles,
            "x_description": x_description,
            "x_cache_part": x_cache_part,
            # 原始 X 参数回显：前端从历史结果借缓存任务导出输入文件时用
            "x_request": {
                "solvent_id": solvent_id if x_type == "solvent" else None,
                "ald2_smiles": ald2_smiles if x_type == "other_dimer" else None,
                "amine2_smiles": amine2_smiles if x_type == "other_dimer" else None,
                "custom_smiles": custom_smiles if x_type == "custom" else None,
            },
            "method": method,
            "method_label": METHODS[method]["label"],
            "e_bind_hartree": e_bind,
            "e_bind_kcal": e_bind * HARTREE_TO_KCAL,
            "e_bind_kj": e_bind * HARTREE_TO_KJ,
            "energies_hartree": {"dimer": e_d, "x": e_x, "complex": e_c},
            "gap_ev": {"dimer": parse_gap_ev(out_d),
                       "x": parse_gap_ev(out_x),
                       "complex": parse_gap_ev(out_c)},
            "dipole_debye": {"dimer": parse_dipole_debye(out_d),
                             "x": parse_dipole_debye(out_x),
                             "complex": parse_dipole_debye(out_c)},
            "complex_atom_count": n_atoms,
            # 原子计数口径：复合物 = 二聚体 + X；self_stack 时 X=二聚体自身 → complex = 2×dimer
            "atom_budget": {"dimer": n_d, "x": n_x, "complex": n_atoms},
            "complex_xyz": opt_xyz,
            "fragment_ranges": _fragment_ranges(n_d, n_atoms),
            "geometry": geo,
            "energy_definition": "relaxed_fragments",
            "sampling": sampling,
            "elapsed_sec": round(time.time() - started, 2),
        }
    finally:
        # xtb 每个子目录会产生大量中间文件，尽力清理（失败不影响结果）
        import shutil
        shutil.rmtree(job_dir, ignore_errors=True)


def compute_pair_binding(smiles_a: str, smiles_b: str, method: str = "gfn2",
                         on_stage=None, jobs_root: Path | None = None,
                         n_samples: int | None = None,
                         complex_xyz: str | None = None,
                         cancel_event: threading.Event | None = None) -> dict:
    """任意双分子模式（选项2）：A···B 复合物结合能，不经过二聚体生成。

    E_bind = E(A·B 复合物) − E(A) − E(B)。ald/amine 字段位复用为分子 A/B，
    结果字段与 compute_binding 对齐（energies/gap/dipole 的 "dimer"/"x" 键
    在 pair 模式下分别对应分子 A / 分子 B），dimer_smiles 置 None，
    x_description 固定为「A···B 直接结合」，x_type 置 None。
    complex_xyz：可选，外部提供的 A···B 复合物初猜 xyz（手动摆放/构象采样
    产物），原子顺序须为 A 在前、B 在后。

    Raises:
        DftError: 任何一步失败（message 为中文原因）
    """
    if method not in METHODS:
        raise DftError(f"未知方法档位：{method}（可选 gfnff / gfn2）")

    canon_a = canonicalize_smiles(smiles_a)
    canon_b = canonicalize_smiles(smiles_b)
    if canon_a is None:
        raise DftError(f"分子 A 的 SMILES 无法解析：{(smiles_a or '')[:80]}")
    if canon_b is None:
        raise DftError(f"分子 B 的 SMILES 无法解析：{(smiles_b or '')[:80]}")
    for canon in (canon_a, canon_b):
        mol = Chem.MolFromSmiles(canon)
        if mol is not None:
            _check_elements(mol)
    n_a, n_b = fragment_atom_counts(canon_a, canon_b, complex_xyz)
    n_atoms = n_a + n_b

    if xtb_binary() is None:
        raise DftError("未安装计算引擎：未找到 xtb 二进制（vendor/xtb/bin/xtb.exe），"
                       "无法执行量子化学计算")

    def stage(hint: str) -> None:
        if on_stage is not None:
            try:
                on_stage(hint)
            except Exception:
                pass

    if jobs_root is None:
        jobs_root = runtime_config.user_data_root() / "dft_jobs"
    tag = hashlib.sha1(
        f"pair|{canon_a}|{canon_b}|{method}|{time.time_ns()}".encode()
    ).hexdigest()[:12]
    job_dir = Path(tempfile.mkdtemp(prefix=f"dft_{tag}_", dir=_ensure_dir(jobs_root)))

    timeout = method_timeout(method)
    args = METHODS[method]["args"]
    started = time.time()

    try:
        stage("正在生成分子 A 的 3D 构象…")
        xyz_a = embed_monomer_xyz(canon_a)
        stage("正在优化分子 A 几何…")
        out_a, _ = _run_xtb(xyz_a, args, job_dir / "a", timeout,
                            **_cancel_kwargs(cancel_event))

        if canon_b == canon_a:
            # A 与 B 同分子：能量与描述符直接复用（省一次 xtb）
            stage("分子 B 与 A 相同，复用 A 的计算结果…")
            out_b = out_a
        else:
            stage("正在生成分子 B 的 3D 构象…")
            xyz_b = embed_monomer_xyz(canon_b)
            stage("正在优化分子 B 几何…")
            out_b, _ = _run_xtb(xyz_b, args, job_dir / "b", timeout,
                                **_cancel_kwargs(cancel_event))

        stage("正在构造 A···B 复合物初猜…")
        if n_atoms > LARGE_SYSTEM_ATOMS:
            stage(f"体系较大（复合物 {n_atoms} 个原子），预计耗时较长，请耐心等待…")
        out_c, opt_xyz, geo, sampling = relax_complex(
            canon_a, canon_b, method, job_dir, n_a=n_a, n_samples=n_samples,
            complex_xyz=complex_xyz, on_stage=stage, cancel_event=cancel_event)

        stage("正在解析计算结果…")
        e_a, e_b, e_c = (parse_energy(out_a), parse_energy(out_b),
                         parse_energy(out_c))
        if e_a is None or e_b is None or e_c is None:
            raise DftError("xtb 输出中未找到总能量（TOTAL ENERGY），无法计算结合能")
        e_bind = e_c - e_a - e_b

        return {
            "mode": "pair",
            "smiles_a": canon_a,
            "smiles_b": canon_b,
            "dimer_smiles": None,
            "dimer_multi_site": False,
            "dimer_note": None,
            "x_type": None,
            "x_smiles": canon_b,
            "x_description": PAIR_X_DESCRIPTION,
            "x_cache_part": f"pair:{canon_b}",
            "x_request": {"solvent_id": None, "ald2_smiles": None,
                          "amine2_smiles": None, "custom_smiles": None},
            "method": method,
            "method_label": METHODS[method]["label"],
            "e_bind_hartree": e_bind,
            "e_bind_kcal": e_bind * HARTREE_TO_KCAL,
            "e_bind_kj": e_bind * HARTREE_TO_KJ,
            # "dimer"/"x" 键与二聚体模式对齐，pair 模式下分别对应分子 A / B
            "energies_hartree": {"dimer": e_a, "x": e_b, "complex": e_c},
            "gap_ev": {"dimer": parse_gap_ev(out_a),
                       "x": parse_gap_ev(out_b),
                       "complex": parse_gap_ev(out_c)},
            "dipole_debye": {"dimer": parse_dipole_debye(out_a),
                             "x": parse_dipole_debye(out_b),
                             "complex": parse_dipole_debye(out_c)},
            "complex_atom_count": n_atoms,
            # pair 模式口径：复合物 = 分子 A + 分子 B（无二聚体生成、不扩大结构）
            "atom_budget": {"dimer": n_a, "x": n_b, "complex": n_atoms},
            "complex_xyz": opt_xyz,
            "fragment_ranges": _fragment_ranges(n_a, n_atoms),
            "geometry": geo,
            "energy_definition": "relaxed_fragments",
            "sampling": sampling,
            "elapsed_sec": round(time.time() - started, 2),
        }
    finally:
        import shutil
        shutil.rmtree(job_dir, ignore_errors=True)


def _ensure_dir(p: Path) -> str:
    p.mkdir(parents=True, exist_ok=True)
    return str(p)
