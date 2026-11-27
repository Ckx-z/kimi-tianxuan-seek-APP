"""DFT 异步任务注册表：内存 job 字典 + 后台线程执行，供 API 轮询。

- create_job: 查缓存（命中直接 done + cached=True）→ 否则起后台线程
- 工作线程执行 engine.compute_binding，on_stage 回调更新 progress_hint
- 完成后写 dft_log.jsonl、存缓存、附带收藏联动信息
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import cache as dft_cache
from . import citations
from . import dimer as dimer_mod
from . import engine
from . import geometry
from . import log as dft_log
from . import psi4_backend

try:
    from src import runtime_config
except ImportError:  # pragma: no cover
    import runtime_config  # type: ignore

# 计算后端：xtb 快速档（默认）| psi4 真 DFT 精度档
BACKENDS = ("xtb", "psi4")
logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_JOBS: dict[str, dict] = {}
# 任务取消事件注册表：request_cancel 置位 → 各计算后端子进程轮询检查并终止
_CANCEL_EVENTS: dict[str, threading.Event] = {}

MAX_JOBS = 200  # 超出后淘汰最旧的已完成任务，防止内存膨胀

_PERSIST_LOCK = threading.Lock()  # 落盘互斥（tmp+replace 原子写，防并发交错）


def _job_store_path() -> Path:
    """任务注册表落盘路径（user_data_root，frozen 时为 %APPDATA%/COF-Film-Recommend/data）。"""
    return runtime_config.user_data_root() / "dft_jobs.json"


def _persist() -> None:
    """把任务注册表快照写入 dft_jobs.json（尽力而为，失败不影响计算主流程）。"""
    try:
        with _PERSIST_LOCK:
            with _LOCK:
                snapshot = {job_id: dict(job) for job_id, job in _JOBS.items()}
            path = _job_store_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(snapshot, ensure_ascii=False),
                           encoding="utf-8")
            for attempt in range(4):
                try:
                    tmp.replace(path)
                    break
                except PermissionError:
                    # Windows readers briefly hold the destination open during polling.
                    if attempt == 3:
                        raise
                    time.sleep(0.04 * (attempt + 1))
    except (OSError, TypeError, ValueError) as exc:
        logger.warning("DFT 任务状态写入失败: %s", exc)


def load_persisted_jobs() -> None:
    """进程启动时恢复上次的任务注册表；遗留 pending/running 标为 interrupted。

    由 FastAPI lifespan 调用（见 api/main.py）；测试可显式调用以模拟重启。
    """
    try:
        path = _job_store_path()
        if not path.is_file():
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        with _LOCK:
            for jid, j in data.items():
                if not isinstance(j, dict) or not jid:
                    continue
                if j.get("status") in ("pending", "running"):
                    j["status"] = "interrupted"
                    j["progress_hint"] = "服务重启，任务已中断"
                    j.setdefault("error", "服务重启导致任务中断（参数已保留，可重新提交）")
                _JOBS[jid] = j
    except Exception:
        pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _find_favorite(smiles_a: str, smiles_b: str) -> dict | None:
    """收藏联动：两种单体序都查一次（收藏按醛/胺位次存储，DFT 输入无序）。"""
    try:
        from favorites import store as fav_store
    except Exception:
        try:
            from src.favorites import store as fav_store  # type: ignore
        except Exception:
            return None
    fav = fav_store.find_favorite_by_pair(smiles_a, smiles_b) or \
        fav_store.find_favorite_by_pair(smiles_b, smiles_a)
    if not fav:
        return None
    folder = fav_store.get_folder(str(fav.get("folder_id") or ""))
    snap = fav.get("latest_prediction")
    return {
        "id": fav.get("id"),
        "folder_id": fav.get("folder_id"),
        "folder_name": (folder or {}).get("name", "收藏夹1"),
        "aldehyde_name": (fav.get("aldehyde") or {}).get("name", ""),
        "amine_name": (fav.get("amine") or {}).get("name", ""),
        "has_prediction": isinstance(snap, dict) and snap.get("score") is not None,
        "has_dft": isinstance(fav.get("dft_snapshot"), dict),
    }


def _prune_locked() -> None:
    if len(_JOBS) <= MAX_JOBS:
        return
    finished = sorted(
        ((j["created_at"], jid) for jid, j in _JOBS.items()
         if j["status"] in ("done", "failed")))
    for _, jid in finished[: len(_JOBS) - MAX_JOBS]:
        _JOBS.pop(jid, None)


def _sampler_tag(backend: str, method: str, n_samples: int | None,
                 with_props: bool | None = None, *, optimize: bool | None = None,
                 complex_xyz: str | None = None, psi4_candidates: int = 1) -> str:
    """Cache identity of the current geometry and validation protocol."""
    tags = ["geometry-v3"]
    if complex_xyz is not None:
        tags.append(f"xyz:{geometry.xyz_fingerprint(complex_xyz)}")
    elif backend == "psi4" or method == "gfn2":
        tags.append(f"samples:{n_samples}" if n_samples is not None else
                    f"auto:{engine.mc_sample_count()}")
    if backend == "psi4" and optimize:
        tags.append("dft-opt")
    if (backend == "psi4" and complex_xyz is None and n_samples != 1
            and psi4_candidates > 1):
        tags.append(f"cp-candidates:{psi4_candidates}")
    if backend == "psi4" and with_props is False:
        tags.append("noprops")
    return "|".join(tags)


def create_job(ald_smiles: str, amine_smiles: str, method: str,
               x_type: str = "self_stack", solvent_id: str | None = None,
               ald2_smiles: str | None = None, amine2_smiles: str | None = None,
               custom_smiles: str | None = None, mode: str = "dimer",
               backend: str = "xtb", n_samples: int | None = None,
               optimize: bool | None = None,
               threads: int | None = None,
               with_props: bool | None = None,
               complex_xyz: str | None = None, *, psi4_candidates: int = 1) -> dict:
    """建任务。缓存命中 → 直接 done；否则 pending 并起后台线程。

    mode="pair" 时 ald/amine 参数位复用为分子 A/B，忽略 x_type 相关字段。
    backend="psi4" 时 method 为 psi4_backend.PSI4_METHODS 键，走真 DFT 精度档。
    n_samples：MC 取向采样数（None=默认；1=旧单取向初猜口径）。
    optimize：仅 psi4 档——是否做 Psi4 全几何优化（None=后端默认 False，单点提速）。
    threads：仅 psi4 档——并行线程数（None=环境变量/配置/默认 4）。
    complex_xyz：可选外部复合物初猜 xyz（手动摆放/构象采样产物），
        提供时跳过自动初猜，并按完整有序坐标查缓存。
    """
    probe = _cache_probe_key(ald_smiles, amine_smiles, method, x_type,
                             solvent_id, ald2_smiles, amine2_smiles,
                             custom_smiles, mode, backend, n_samples,
                             with_props=with_props, optimize=optimize,
                             complex_xyz=complex_xyz, psi4_candidates=psi4_candidates)
    job_id = uuid.uuid4().hex[:16]
    job = {
        "job_id": job_id,
        "status": "pending",
        "progress_hint": "排队等待计算…",
        "progress_percent": 0,
        "method": method,
        "mode": mode,
        "backend": backend,
        "n_samples": n_samples,
        "optimize": optimize,
        "psi4_candidates": psi4_candidates,
        "threads": threads,
        "with_props": with_props,
        "complex_xyz": complex_xyz,
        "cache_key": probe[0] if probe is not None else None,
        "ald_smiles_input": ald_smiles,
        "amine_smiles_input": amine_smiles,
        "x_type": x_type,
        "solvent_id": solvent_id,
        "ald2_smiles": ald2_smiles,
        "amine2_smiles": amine2_smiles,
        "custom_smiles": custom_smiles,
        "result": None,
        "error": None,
        "cached": False,
        "created_at": _utc_now(),
    }
    with _LOCK:
        _JOBS[job_id] = job
        _prune_locked()
    _persist()

    if probe is not None:
        key, canon_ald, canon_amine = probe
        hit = dft_cache.load_cache(key)
        if hit is not None:
            result = dict(hit)
            result["cached"] = True
            # 旧缓存没有 citations 字段：命中时补方法引用（v1.5.4）
            _sampling = result.get("sampling")
            result["citations"] = citations.citations_for(
                result.get("method"), backend=backend,
                sampling=_sampling.get("engine")
                if isinstance(_sampling, dict) else None)
            # pair 模式无单体组归属，不做收藏联动
            result["favorite"] = None if mode == "pair" else \
                _find_favorite(canon_ald, canon_amine)
            job.update(status="done", progress_hint="命中缓存，直接返回历史结果",
                       progress_percent=100, result=result, cached=True)
            _persist()
            return job

    t = threading.Thread(target=_run_job, args=(job_id,), daemon=True,
                         name=f"dft-job-{job_id}")
    t.start()
    _persist()
    return job


def _cache_probe_key(ald_smiles, amine_smiles, method, x_type,
                     solvent_id, ald2_smiles, amine2_smiles,
                     custom_smiles, mode="dimer", backend="xtb",
                     n_samples=None, with_props=None, *, optimize=None,
                     complex_xyz=None, psi4_candidates=1):
    """尽力算出 (缓存 key, 规范化 A, 规范化 B)；任一步失败返回 None。"""
    try:
        methods = engine.METHODS if backend == "xtb" else psi4_backend.PSI4_METHODS
        method = psi4_backend.resolve_method_key(method) \
            if backend == "psi4" else method
        if method not in methods:
            return None
        tag = _sampler_tag(backend, method, n_samples, with_props=with_props,
                           optimize=optimize, complex_xyz=complex_xyz, psi4_candidates=psi4_candidates)
        canon_ald = engine.canonicalize_smiles(ald_smiles)
        canon_amine = engine.canonicalize_smiles(amine_smiles)
        if not canon_ald or not canon_amine:
            return None
        if mode == "pair":
            return (dft_cache.cache_key(
                        canon_ald, f"pair:{canon_amine}", method, mode="pair",
                        backend=backend, sampler_tag=tag),
                    canon_ald, canon_amine)
        dim = dimer_mod.make_dimer(canon_ald, canon_amine)
        _, _, x_part = engine.resolve_x(
            x_type, dim["smiles"], solvent_id=solvent_id,
            ald2_smiles=ald2_smiles, amine2_smiles=amine2_smiles,
            custom_smiles=custom_smiles)
        return (dft_cache.cache_key(dim["smiles"], x_part, method,
                                    backend=backend, sampler_tag=tag),
                canon_ald, canon_amine)
    except Exception:
        return None


def get_job(job_id: str) -> dict | None:
    with _LOCK:
        job = _JOBS.get(job_id)
        return dict(job) if job else None


def probe_cache_key(ald_smiles, amine_smiles, method, x_type="self_stack",
                    solvent_id=None, ald2_smiles=None, amine2_smiles=None,
                    custom_smiles=None, mode="dimer", backend="xtb",
                    n_samples=None, with_props=None, *, optimize=None,
                    complex_xyz=None, psi4_candidates=1):
    """公开的缓存 key 探测（删除缓存端点用，口径与 create_job 探缓存一致）。

    Returns: (key, canon_a, canon_b) 或 None（任一步规范化失败）。
    """
    return _cache_probe_key(ald_smiles, amine_smiles, method, x_type,
                            solvent_id, ald2_smiles, amine2_smiles,
                            custom_smiles, mode, backend, n_samples,
                            with_props=with_props, optimize=optimize,
                            complex_xyz=complex_xyz, psi4_candidates=psi4_candidates)


def load_self_stack_cache(dimer_smiles: str, method: str) -> dict | None:
    """Read the current automatic result, with legacy results available to context readers."""
    current = _sampler_tag("xtb", method, None)
    for tag in (current, current.replace("geometry-v3", "geometry-v2", 1), None):
        hit = dft_cache.load_cache(dft_cache.cache_key(dimer_smiles, "self_stack", method, sampler_tag=tag))
        if hit is not None:
            return hit
    return None


def cancel_event_for(job_id: str) -> threading.Event:
    """取（或登记）任务的取消事件；同一 job 始终复用同一个 Event。"""
    with _LOCK:
        ev = _CANCEL_EVENTS.get(job_id)
    if ev is None:
        ev = threading.Event()
        with _LOCK:
            existing = _CANCEL_EVENTS.get(job_id)
            if existing is not None:
                return existing
            _CANCEL_EVENTS[job_id] = ev
    return ev


def request_cancel(job_id: str) -> tuple[bool, dict | None]:
    """请求取消任务。

    Returns:
        (ok, job)：ok=False 且 job 非 None = 任务已终态不可取消；
        job 为 None = 任务不存在。
    """
    with _LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            return False, None
        if job["status"] not in ("pending", "running"):
            return False, dict(job)
        job["progress_hint"] = "正在取消计算…"
        ev = _CANCEL_EVENTS.get(job_id)
        if ev is None:
            ev = threading.Event()
            _CANCEL_EVENTS[job_id] = ev
    ev.set()
    _persist()
    with _LOCK:
        return True, dict(_JOBS.get(job_id) or {})


def _stage_percent(hint: str) -> int:
    """把阶段提示映射为 0-100 进度（关键字分级，供进度条展示）。

    阶段细分（与 v1.5.0 需求对齐）：构象生成 0-20 / 结构优化 20-50 /
    单点能计算 50-80 / 结果汇总 80-90。100 仅由终态（done/缓存命中）
    直接写入，绝不因阶段文案带「完成」字样而提前到 100
    （v1.5.0 修复：如「Psi4 初始化完成」曾误触发 100）。
    """
    text = hint or ""
    if text.startswith("Psi4 候选单点复评"):
        return 55
    if any(k in text for k in ("排队", "已提交", "准备计算", "恢复任务", "提交计算")):
        return 3
    if any(k in text for k in ("初猜", "构象", "采样", "摆放", "构造", "筛选")):
        return 15
    if "优化" in text:
        return 40
    if any(k in text for k in ("单点", "能量", "SCF", "结合能", "BSSE",
                               "counterpoise", "轨道", "偶极", "初始化")):
        return 65
    if any(k in text for k in ("解析", "汇总", "归档", "写出")):
        return 88
    return 50


def _run_job(job_id: str) -> None:
    cancel_ev = cancel_event_for(job_id)
    with _LOCK:
        job = _JOBS[job_id]
    ald_smiles = job["ald_smiles_input"]
    amine_smiles = job["amine_smiles_input"]
    method = job["method"]
    x_type = job.get("x_type") or "self_stack"
    mode = job.get("mode") or "dimer"
    backend = job.get("backend") or "xtb"
    n_samples = job.get("n_samples")
    if backend == "psi4":
        method = psi4_backend.resolve_method_key(method)

    def on_stage(hint: str) -> None:
        with _LOCK:
            j = _JOBS.get(job_id)
            if j:
                j["progress_hint"] = hint
                if j["status"] in ("pending", "running"):
                    j["progress_percent"] = max(
                        j.get("progress_percent", 0), _stage_percent(hint))

    with _LOCK:
        job["status"] = "running"
        job["progress_hint"] = "正在准备计算…"
        job["progress_percent"] = 2
    _persist()

    log_base = {
        "smiles_a": ald_smiles, "smiles_b": amine_smiles,
        "x_type": x_type, "method": method, "mode": mode, "backend": backend,
        "n_samples": n_samples,
    }

    try:
        if cancel_ev.is_set():
            # 排队期间已被取消：不启动任何子进程，直接终态
            dft_log.log_dft({**log_base, "status": "cancelled",
                             "error": "任务已取消"})
            with _LOCK:
                job.update(status="cancelled", error="任务已取消",
                           progress_hint="任务已取消")
            _persist()
            return
        if backend == "psi4":
            # 精度档：真 DFT（ωB97X-D3BJ/def2-SVP 或 B3LYP/6-31G(d,p) + BSSE）
            psi4_kwargs: dict = {}
            if job.get("optimize") is not None:
                psi4_kwargs["optimize"] = bool(job["optimize"])
            if job.get("threads"):
                psi4_kwargs["threads"] = int(job["threads"])
            if job.get("with_props") is not None:
                psi4_kwargs["with_props"] = bool(job["with_props"])
            if job.get("psi4_candidates", 1) > 1:
                psi4_kwargs["psi4_candidates"] = job["psi4_candidates"]
            if mode == "pair":
                result = psi4_backend.compute_pair_binding_psi4(
                    ald_smiles, amine_smiles, method, on_stage=on_stage,
                    n_samples=n_samples,
                    complex_xyz=job.get("complex_xyz"),
                    cancel_event=cancel_ev, **psi4_kwargs)
            else:
                result = psi4_backend.compute_binding_psi4(
                    ald_smiles, amine_smiles, method,
                    x_type=x_type,
                    solvent_id=job.get("solvent_id"),
                    ald2_smiles=job.get("ald2_smiles"),
                    amine2_smiles=job.get("amine2_smiles"),
                    custom_smiles=job.get("custom_smiles"),
                    on_stage=on_stage, n_samples=n_samples,
                    complex_xyz=job.get("complex_xyz"),
                    cancel_event=cancel_ev, **psi4_kwargs)
        elif mode == "pair":
            # 任意双分子模式：A···B 直接结合，跳过二聚体生成与 X 解析
            result = engine.compute_pair_binding(
                ald_smiles, amine_smiles, method, on_stage=on_stage,
                n_samples=n_samples, complex_xyz=job.get("complex_xyz"),
                cancel_event=cancel_ev)
        else:
            result = engine.compute_binding(
                ald_smiles, amine_smiles, method,
                x_type=x_type,
                solvent_id=job.get("solvent_id"),
                ald2_smiles=job.get("ald2_smiles"),
                amine2_smiles=job.get("amine2_smiles"),
                custom_smiles=job.get("custom_smiles"),
                on_stage=on_stage, n_samples=n_samples,
                complex_xyz=job.get("complex_xyz"),
                cancel_event=cancel_ev)
        # 方法引用（作者/期刊/DOI）：随结果落缓存与任务注册表，
        # 前端结果面板渲染为可点击 DOI 链接（v1.5.4 文献 DOI 需求）
        _sampling = result.get("sampling")
        result["citations"] = citations.citations_for(
            result.get("method"), backend=backend,
            sampling=_sampling.get("engine")
            if isinstance(_sampling, dict) else None)
        if cancel_ev.is_set():
            raise engine.JobCancelledError("任务已取消")
        review = (_sampling or {}).get("psi4_review")
        if job["cache_key"] is not None and (not review or review["complete"]):
            dft_cache.save_cache(job["cache_key"], result)
        result["cached"] = False
        # pair 模式无单体组归属，不做收藏联动
        result["favorite"] = None if mode == "pair" else \
            _find_favorite(result["smiles_a"], result["smiles_b"])
        dft_log.log_dft({
            "mode": mode,
            "backend": backend,
            "smiles_a": result["smiles_a"],
            "smiles_b": result["smiles_b"],
            "dimer_smiles": result["dimer_smiles"],
            "dimer_multi_site": result.get("dimer_multi_site", False),
            "dimer_note": result.get("dimer_note"),
            "x_type": result["x_type"],
            "x_smiles": result["x_smiles"],
            "x_description": result["x_description"],
            "x_request": result.get("x_request"),
            "method": method,
            "method_label": result.get("method_label"),
            "status": "done",
            "e_bind_kcal": result["e_bind_kcal"],
            "e_bind_kj": result["e_bind_kj"],
            "gap_ev": result["gap_ev"],
            "dipole_debye": result["dipole_debye"],
            "energies_hartree": result["energies_hartree"],
            "complex_xyz": result["complex_xyz"],
            "fragment_ranges": result.get("fragment_ranges"),
            "sampling": result.get("sampling"),
            "geometry": result.get("geometry"),
            "energy_definition": result.get("energy_definition"),
            "psi4_detail": result.get("psi4_detail"),
            "elapsed_sec": result["elapsed_sec"],
        })
        with _LOCK:
            job.update(status="done", progress_hint="计算完成",
                       progress_percent=100, result=result)
        _persist()
    except engine.JobCancelledError:
        dft_log.log_dft({**log_base, "status": "cancelled",
                         "error": "任务已取消"})
        with _LOCK:
            job.update(status="cancelled", error="任务已取消",
                       progress_hint="任务已取消")
        _persist()
    except engine.DftError as exc:
        msg = str(exc)
        dft_log.log_dft({**log_base, "status": "failed", "error": msg})
        with _LOCK:
            job.update(status="failed", error=msg, progress_hint="计算失败")
        _persist()
    except Exception as exc:  # noqa: BLE001 —— 兜底，绝不把异常吞到线程里
        msg = f"计算出现未预期错误：{type(exc).__name__}: {exc}"
        dft_log.log_dft({**log_base, "status": "failed", "error": msg})
        with _LOCK:
            job.update(status="failed", error=msg, progress_hint="计算失败")
        _persist()
    finally:
        with _LOCK:
            _CANCEL_EVENTS.pop(job_id, None)
