"""Psi4 真实子进程「测试红线」守卫（v2.2.0.1 泄漏事故驱动，测试侧工具）。

事故复盘（2026-10-12）：`tests/test_psi4_backend.py` 有 3 个用例经 API 建了 psi4 任务
却不等终态就结束；pytest teardown 回滚 monkeypatch（假 `detect_psi4` / 假
`compute_binding_psi4`）之后，后台 daemon 线程才抵达**真实**
`psi4_backend.compute_binding_psi4(jobs_root=None)` —— 于是测试会话真的启动了
`E:\\ANACONDA\\envs\\psi4-env\\python.exe run_psi4.py`（真 DFT，累计上万秒 CPU）。
会话结束时 daemon 线程被解释器收掉、子进程成活孤儿：占住 pytest basetemp 目录，
后续任何 pytest 会话在 setup 阶段 `PermissionError [WinError 32]`。

本模块提供两道**测试侧**防线（不改产品计算语义）：

1. `GuardedPopen`：测试会话内拦截「用真实 psi4 解释器跑 run_psi4.py」的启动，
   抛 RuntimeError 阻止真实 DFT 起来，并登记违规（会话结束据此判失败）；
2. `reap_live_run_psi4_children`：会话结束前核对并清理本 pytest 进程遗留的
   `run_psi4.py` 子进程（兜底，防止任何未知路径绕过第 1 道防线）。

显式 opt-in 的真实冒烟用例（`COF_TEST_PSI4_SMOKE=1` →
`test_psi4_backend.py::test_real_psi4_smoke`）自动放行，否则会误伤。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

#: 已拦截的真实 psi4 启动记录（会话结束由 conftest 判定 + 报告）
VIOLATIONS: list[dict] = []
_LOCK = threading.Lock()
_ORIG_POPEN = subprocess.Popen
_ARMED = False


def opt_in_real_psi4() -> bool:
    """是否显式开启「真实 Psi4 冒烟」（COF_TEST_PSI4_SMOKE=1）。"""
    return os.environ.get("COF_TEST_PSI4_SMOKE", "").strip() == "1"


def real_psi4_python() -> str | None:
    """配置链解析出的真实 psi4-env 解释器（只读配置，不做 import 探测）。"""
    paths: list[str] = []
    env = os.environ.get("COF_PSI4_PYTHON", "").strip()
    if env:
        paths.append(env)
    try:
        from src import runtime_config
        p = runtime_config.psi4_python()
        if p is not None:
            paths.append(str(p))
    except Exception:
        pass
    paths.append(r"E:\ANACONDA\envs\psi4-env\python.exe")
    for raw in paths:
        try:
            if Path(raw).is_file():
                return os.path.normcase(os.path.abspath(raw))
        except Exception:
            continue
    return None


def is_real_psi4_launch(argv) -> bool:
    """argv 是否是「真实 psi4 解释器 + run_psi4.py」的启动（= 真 DFT 计算）。"""
    try:
        args = [str(a) for a in argv]
    except Exception:
        return False
    if len(args) < 2:
        return False
    if os.path.basename(args[1]).lower() != "run_psi4.py":
        return False
    exe = os.path.normcase(os.path.abspath(args[0]))
    if "psi4-env" in exe:
        return True
    real = real_psi4_python()
    return bool(real) and exe == real


def _record(argv, kwargs) -> dict:
    rec = {
        "argv": [str(a) for a in argv],
        "cwd": str(kwargs.get("cwd") or ""),
        "thread": threading.current_thread().name,
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    with _LOCK:
        VIOLATIONS.append(rec)
    return rec


class GuardedPopen(_ORIG_POPEN):
    """Popen 子类：真实 psi4 启动一律拦下（保留 Popen 语义，其余调用原样透传）。"""

    def __init__(self, args, *a, **kw):
        if not opt_in_real_psi4():
            argv = args if isinstance(args, (list, tuple)) else [args]
            if is_real_psi4_launch(argv):
                rec = _record(argv, kw)
                raise RuntimeError(
                    "测试红线：禁止在测试会话中启动真实 Psi4 计算（已拦截）——"
                    "请用假解释器/假脚本打桩，详见 tests/_psi4_guard.py；"
                    f"拦截记录：{json.dumps(rec, ensure_ascii=False)}")
        super().__init__(args, *a, **kw)


def install() -> bool:
    """安装守卫；返回是否已武装（显式 opt-in 真实冒烟时不武装）。"""
    global _ARMED
    if opt_in_real_psi4():
        _ARMED = False
        return False
    subprocess.Popen = GuardedPopen  # noqa: F811 —— 全局兜底
    _ARMED = True
    return True


def uninstall() -> None:
    global _ARMED
    subprocess.Popen = _ORIG_POPEN
    _ARMED = False


# ---------------------------------------------------------------- 残留子进程核对

def pid_alive(pid: int) -> bool:
    """进程是否仍存活（Windows 用 OpenProcess+GetExitCodeProcess）。"""
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:  # pragma: no cover - 非 Windows
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _cim_json(command: str):
    """跑一条 PowerShell CIM 查询并解析 JSON（失败返回 None）。"""
    if sys.platform != "win32":
        return None
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             command],
            capture_output=True, text=True, timeout=60, errors="replace",
            encoding="utf-8")
    except Exception:
        return None
    out = (proc.stdout or "").strip()
    if not out:
        return None
    try:
        return json.loads(out)
    except Exception:
        return None


def children_of(pid: int) -> list[dict]:
    """pid 的直接子进程列表（Windows CIM；其他平台返回空）。"""
    data = _cim_json(
        f'Get-CimInstance Win32_Process -Filter "ParentProcessId={int(pid)}" | '
        "Select-Object ProcessId,ParentProcessId,Name,CommandLine | "
        "ConvertTo-Json -Compress")
    if data is None:
        return []
    if isinstance(data, dict):
        data = [data]
    return [d for d in data if isinstance(d, dict)]


def run_psi4_children_of(pid: int) -> list[dict]:
    """pid 子进程中「命令行含 run_psi4.py」的那些（= 泄漏的 psi4 启动器）。"""
    return [c for c in children_of(pid)
            if "run_psi4.py" in str(c.get("CommandLine") or "")]


def kill_pid_tree(pid: int) -> bool:
    """终止 pid 及其整棵子树（Windows taskkill /T；其他平台 kill）。"""
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    if sys.platform == "win32":
        try:
            proc = subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"],
                                  capture_output=True, text=True, timeout=60)
            return proc.returncode == 0
        except Exception:
            return False
    try:  # pragma: no cover - 非 Windows
        os.kill(pid, 9)
        return True
    except OSError:
        return False


def reap_live_run_psi4_children(pid: int | None = None) -> list[int]:
    """清理本进程遗留的 run_psi4.py 子进程；返回被终止的 PID 列表。"""
    target = os.getpid() if pid is None else int(pid)
    killed: list[int] = []
    for child in run_psi4_children_of(target):
        cpid = child.get("ProcessId")
        if cpid and kill_pid_tree(cpid):
            killed.append(int(cpid))
    if killed and _ARMED:
        with _LOCK:
            VIOLATIONS.append({"reaped_pids": killed,
                               "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                               "thread": "conftest-session-teardown"})
    return killed
