"""FastAPI 入口：COF 科研系统 REST API。

启动（开发）：
    E:\\ANACONDA\\python.exe -m uvicorn api.main:app --reload --port 8000
交互文档：http://127.0.0.1:8000/docs

与 Gradio App（app/gradio_app.py）并存，共用 src/ 后端与 data/ 数据，
互不影响；是未来 React/Tauri 独立前端的对接层。
"""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .routers import (assistant, catalogue, dft, diary, evidence_review, favorite_folders, favorites, identity,
                      gnn_feedback, iterate, library, literature, llm, monomers,
                      plan, predict, records)

# frozen（PyInstaller onedir）时资源在 sys._MEIPASS（exe 旁 _internal）
if getattr(sys, "frozen", False):
    PROJECT_ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
else:
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEBAPP_DIST = PROJECT_ROOT / "webapp" / "dist"

@asynccontextmanager
async def lifespan(_app: FastAPI):
    """启动时恢复上次的 DFT 任务注册表（进行中的标为 interrupted）。

    注意：TestClient 不带 with 上下文时不执行 lifespan，因此测试不会
    意外加载真实用户目录的 dft_jobs.json（测试经 conftest 隔离路径）。
    """
    from .routers import dft as dft_router
    try:
        dft_router.jobs.load_persisted_jobs()
    except Exception:
        pass

    # v1.9.8：后台预热本地嵌入模型（bge-m3）。
    # 动机：首次向量/混合检索需在服务端加载模型，实测要 30–60 秒 —— 用户会以为
    # "搜索没反应"（本轮已实测踩坑）。放到启动后台线程里加载，把这段等待从
    # 用户操作期挪到应用启动期；失败不影响任何功能（检索时会再尝试一次）。
    try:
        import threading

        def _warm_embedding() -> None:
            try:
                from literature import embedding
            except ImportError:  # pragma: no cover
                try:
                    from src.literature import embedding  # type: ignore
                except ImportError:
                    return
            try:
                if embedding.provider() == "local":
                    embedding.embed_texts(["预热：COF 成膜"])
            except Exception:
                pass

        threading.Thread(target=_warm_embedding, name="warm-embedding",
                         daemon=True).start()
    except Exception:
        pass
    yield


app = FastAPI(
    title="COF 科研系统 API",
    version="0.1.0",
    description="src/ 后端的 REST 封装：打分 / 收藏 / 实验记录 / 方案卡 / LLM。",
    lifespan=lifespan,
)

# 开发期放开本地前端跨域（React dev server 等）；上线时按域名收紧
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

for r in (predict.router, favorites.router, favorite_folders.router,
          records.router, monomers.router, plan.router, llm.router,
          iterate.router, assistant.router, dft.router, literature.router,
          gnn_feedback.router, library.router, catalogue.router, identity.router, evidence_review.router, diary.router):
    app.include_router(r)


@app.get("/api/health")
def health():
    """存活 + 模型可用性（不触发 GNN subprocess，仅树模型加载态）。

    version 字段（2026-08-26 版本握手）：Electron 主进程据此判断
    "连上的后端是否与自己同版本"，设置页"版本三显"也读取它。
    """
    from . import __version__
    from .deps import get_predictor
    pred = get_predictor()
    return {
        "status": "ok",
        "version": __version__,
        "tree_available": pred.tree_available,
        "gnn_available": pred.gnn_available,
        "routing": pred.router is not None,
    }


class SPAStaticFiles(StaticFiles):
    """静态托管 React 构建产物，未命中的非 /api 路径回退 index.html（SPA 路由）。

    缓存策略（2026-08-20 事故修复）：Electron 内嵌 Chromium 对
    http://localhost:<port>/ 做启发式磁盘缓存，版本升级后同 origin 会
    直接吃旧缓存 → 用户看到上一版界面。因此：
    - index.html（及 SPA 回退）：no-cache，每次启动必须回源校验；
    - assets/ 下带内容哈希的 JS/CSS：immutable 长缓存（内容变哈希变）。
    """

    async def get_response(self, path: str, scope):  # type: ignore[override]
        try:
            resp = await super().get_response(path, scope)
            self._apply_cache_headers(resp, path)
            return resp
        except StarletteHTTPException as exc:
            if exc.status_code == 404:
                # 带扩展名的路径（.js/.css/.png 等静态资源）缺失必须回真 404
                # ——若回退成 index.html，module script 会因 MIME 是 text/html
                # 而白屏且极难排查；SPA 前端路由不含扩展名，不受影响
                if "." in path.replace("\\", "/").rsplit("/", 1)[-1]:
                    raise
                resp = await super().get_response("index.html", scope)
                resp.headers["Cache-Control"] = "no-cache"
                return resp
            raise

    @staticmethod
    def _apply_cache_headers(resp, path: str) -> None:
        # 不依赖 path 的具体形态（mount 点不同 path 取值不同），
        # 按内容类型与哈希资源目录判断，保证各入口一致生效。
        ctype = resp.headers.get("content-type", "")
        if "text/html" in ctype:
            resp.headers["Cache-Control"] = "no-cache"
        elif "assets/" in path.replace("\\", "/"):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"


# 挂载在路由注册之后：/api/* 由上方 router 优先匹配，其余路径走静态文件
if WEBAPP_DIST.is_dir():
    app.mount("/", SPAStaticFiles(directory=str(WEBAPP_DIST), html=True), name="webapp")
