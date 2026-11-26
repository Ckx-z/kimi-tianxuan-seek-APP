"""文献解析 LLM（v1.9.0）：独立配置（与助手 LLM 隔离）+ 全维度结构化提取。

设置：user_app_root()/config/literature_llm_settings.local.json
{
  "enabled": true,                      // 总开关（默认关 → 降级正则扫描）
  "base_url": "https://.../v1",        // OpenAI 兼容端点
  "api_key": "...",                    // 只落本机配置文件（gitignored）
  "model": "...",
  "embedding_provider": "off|local|online",   // 见 src/literature/embedding.py
  "embedding_model": "Qwen/Qwen3-Embedding-0.6B",
  "embedding_api_key": "..."           // online 提供方 key（可选）
}

解析（parse_text）：prompt 强制「先识别文献中共有几组实验 → 逐组输出」，
每条必须带 group_id 与 evidence；输出超长分段解析再合并；失败重试 1 次；
未启用/失败 → 降级 RDKit 正则扫描（monomer_pair 候选，无标签）。
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request

try:
    from src import runtime_config
except ImportError:  # pragma: no cover
    import runtime_config  # type: ignore

logger = logging.getLogger(__name__)

SETTINGS_PATH = runtime_config.user_app_root() / "config" \
    / "literature_llm_settings.local.json"

MAX_TEXT_CHARS = 24000       # 单次解析注入上限（全文超长分段）
_MAX_PAIRS_PREVIEW = 30

# 推理模型（deepseek 系等）会把 max_tokens 先花在 reasoning_content 上：
# 预算 4000 时实测 reasoning_tokens=4000、content 为空、finish_reason=length，
# 导致解析结果 0 条被误判为「功能坏了」。默认给足预算，并在 content 为空时
# 自动翻倍重试（上限 _MAX_TOKENS_CEILING）。
DEFAULT_MAX_TOKENS = 16000
_MAX_TOKENS_CEILING = 32000

_PROMPT = (
    "你是科研文献解析助手。请阅读下面的 COF（共价有机框架）成膜文献片段，"
    "提取其中的**每一组实验**的结构化信息。\n"
    "【第一步】先识别文中一共有几组实验（按单体组合/合成条件区分），给每组"
    "一个编号 group_id（沿用文中编号，如 G1/G2/D3；无编号则用 E1/E2...）。\n"
    "【第二步】逐组输出 JSON 数组（不要 markdown 围栏、不要多余文字），"
    "每条一个对象：\n"
    "{\n"
    ' "group_id": "G1", "experiment": "组描述（体系+方法一句话）",\n'
    ' "kind": "monomer|monomer_pair|film_outcome|condition|characterization|'
    'property|conclusion|dft",\n'
    ' "ald_smiles": "...", "amine_smiles": "...",     // monomer_pair/film_outcome\n'
    ' "stoichiometry": "...", "topology": "...", "synthesis_method": "...",\n'
    ' "experiment_event_id": "同一具体尝试及阶段的稳定编号；不同条件或阶段分别编号",\n'
    ' "experiment_stage": "precursor_synthesis|cof_synthesis|film_fabrication|'
    'postprocessing|characterization|adsorption_test|unknown",\n'
    ' "outcome_state": "success|failed|not_attempted|not_reported|uncertain",\n'
    ' "film_attempted": true|false|null, "film_type": "freestanding|supported|unknown",\n'
    ' "film_label": 1|0.5|0|null, // 仅有明确成膜尝试及结果证据时使用数字；未知必须null\n'
    ' "product_form": "原文产物形态，未知留空", "crystallinity": "原文晶型证据，未知留空",\n'
    ' "claim_type": "reported_fact|author_interpretation|calculated_value|exploration_hypothesis",\n'
    ' "conditions": {"solvent": "...", "temperature": "...", "catalyst": "...",'
    ' "modulator": "...", "time": "...", "atmosphere": "..."},\n'
    ' "technique": "PXRD|FTIR|BET|SEM|TEM|AFM|PL|UVVis|NMR|TGA|XPS|'
    'contact_angle|separation_flux|separation_selectivity|mechanical|'
    'photocatalysis|electrochem|dft",\n'
    ' "sample": "该表征对应的体系/样品名",\n'
    ' "metrics": [{"name": "指标名(如PLQY/比表面积/2θ峰位/截留率/选择性系数)",'
    ' "value": 数值, "unit": "单位"}],\n'
    ' "conclusion": "一句话结论", "property_name": "...",\n'
    ' "dft_method": "...", "dft_target": "...",\n'
    ' "monomer_smiles": "...", "monomer_role": "...", "monomer_cas": "...",\n'
    ' "evidence": "原文依据句（必须逐字引用文中原句，≤200字）"\n'
    "}\n"
    "【规则】1) 每个对象必须带 group_id 与 evidence；2) 只提取文中明确出现"
    "的信息，不要编造；3) 表征数据提取数值（metrics），多峰/多指标拆多条；"
    "只有定性结论（如「SEM 显示连续致密膜」）时也输出该 characterization 条，"
    "把结论写进 conclusion（metrics 可留空）；\n"
    "   technique 必须用规范写法之一：PXRD / FTIR / BET / SEM / TEM / AFM / "
    "PL / UVVis / NMR / TGA / XPS / contact_angle / separation_flux / "
    "separation_selectivity / mechanical / photocatalysis / electrochem / "
    "dft（XRD 写成 PXRD、IR 写成 FTIR、UV-Vis 写成 UVVis）；\n"
    "4) 同一次具体尝试的 condition/characterization/property 才能挂同一实验事件；"
    "同一单体配对在不同条件下的成功与失败必须分别保留，不混合配方；"
    "前驱体/粉末合成、后续成膜、后处理及吸附是不同阶段，不跨阶段继承标签；\n"
    "5) 严格区分成功、明确失败、未尝试、未报告和不确定。未报告成膜时用not_reported，"
    "明确未做成膜用not_attempted，证据无法判断用uncertain；这三种状态film_label=null。"
    "粉末、凝胶、低结晶性、未尝试成膜都不能直接当成成膜失败；只有原文明示在"
    "具体成膜尝试及观察窗口下失败才给0。分别提取化学反应、结晶性、膜连续性、"
    "自支撑/基底支撑、机械完整性，不以低结晶性推断不能成膜；\n"
    "6) **SMILES 纪律**：monomer_pair / film_outcome / monomer 必须给出原文"
    "明确出现的 SMILES（monomer 用 monomer_smiles）；原文/图中没有给出结构式时"
    "**不要输出**这些 kind，改输出 condition / characterization / property / "
    "conclusion 等不依赖 SMILES 的条目。禁止用空字符串占位。\n"
    "7) 所有输出均是待审核提取，review_status=unreviewed、training_eligible=false；"
    "不得自报人工核准、reviewed_by或reviewed_at。缺少可信PDF页映射时不能编造页码，"
    "分段编号不是PDF页号。原文给出的表图/样品/章节位置可原样记录为待核验来源。"
    "未提供信息的字段留空或null，不能强制补出成膜结论。\n\n文献片段：\n"
)

_RETRY_PROMPT = "格式错误。请严格只输出 JSON 数组（每条对象含 group_id 与 evidence）。"

_SMILES_TOKEN = re.compile(r"[A-Za-z0-9@+\-\[\]()\\/#%=.]{6,}")
_OUTCOME_STATES = {"success", "failed", "not_attempted", "not_reported", "uncertain"}
_UNKNOWN_OUTCOMES = {"not_attempted", "not_reported", "uncertain"}


def _quarantine_unmapped_pages(out: dict, raw_values: dict) -> bool:
    """Text-only parsing cannot establish any model-provided PDF page map."""
    candidates = [dict(value) for value in out.get("candidate_source_locators", [])
                  if isinstance(value, dict)] if isinstance(out.get("candidate_source_locators"), list) else []
    page_keys = {"pdf_page", "printed_page", "page", "page_index", "page_number",
                 "page_start", "page_end"}
    changed = False

    def clean(locator):
        nonlocal changed
        if not isinstance(locator, dict) or not page_keys.intersection(locator):
            return locator
        changed = True
        candidates.append(dict(locator))
        return {key: value for key, value in locator.items() if key not in page_keys}

    for field in ("source_locator", "source_locators", "field_evidence"):
        value = out.get(field)
        original = json.loads(json.dumps(value)) if value is not None else None
        if field == "source_locator":
            revised = clean(value)
        elif field == "source_locators" and isinstance(value, list):
            revised = [clean(locator) for locator in value]
        elif field == "field_evidence" and isinstance(value, dict):
            revised = {key: [clean(locator) for locator in locators]
                       if isinstance(locators, list) else locators
                       for key, locators in value.items()}
        else:
            revised = value
        if revised != original:
            raw_values.setdefault(field, original)
            out[field] = revised
    if candidates:
        out["candidate_source_locators"] = candidates
    return changed


def _unreviewed_entry(item: dict) -> dict:
    """Treat model/regex output as an extraction proposal, never as approval."""
    out = dict(item)
    warnings = []
    for key in ("status", "reviewer", "reviewer_id", "reviewed_by", "reviewed_at",
                "reviewed", "confirmed", "human_verified", "approved",
                "approved_by", "approved_at", "verification_status"):
        out.pop(key, None)
    out["review_status"] = "unreviewed"
    out["training_eligible"] = False
    if isinstance(out.get("field_review_status"), dict):
        out["field_review_status"] = {str(key): "unreviewed" for key in out["field_review_status"]}
    raw_values = dict(out.get("raw_values")) if isinstance(out.get("raw_values"), dict) else {}
    if _quarantine_unmapped_pages(out, raw_values):
        warnings.append("纯文本未提供可信页映射：模型自报页码已隔离到candidate_source_locators及raw_values，未作为主定位。")
    state = str(out.get("outcome_state") or "").strip()
    explicit_state = state in _OUTCOME_STATES
    if not explicit_state:
        state = "uncertain"
    stage = str(out.get("experiment_stage") or "unknown").strip()
    form = str(out.get("product_form") or "").strip().lower()
    no_film_stage = stage in {"precursor_synthesis", "monomer_synthesis", "powder_synthesis"}
    nonfilm_product = form in {"powder", "gel", "粉末", "凝胶"}
    attempted = out.get("film_attempted")
    if attempted is False:
        state = "not_attempted"
        explicit_state = True
    elif no_film_stage or (nonfilm_product and attempted is not True):
        # A solid or intermediate is not evidence that a film was attempted.
        if state not in {"not_reported", "not_attempted"}:
            state = "uncertain"
        explicit_state = True
        warnings.append("非成膜阶段或粉末/凝胶观察不能直接作为成膜失败，需核对成膜尝试与对应阶段。")
    out["outcome_state"] = state
    if item.get("outcome_state") not in (None, "", state):
        raw_values.setdefault("outcome_state", item["outcome_state"])
    if "film_label" in out or out.get("kind") == "film_outcome":
        raw_label = out.get("film_label")
        try:
            label = float(raw_label) if raw_label is not None and not isinstance(raw_label, bool) else None
        except (TypeError, ValueError):
            label = None
        if label not in {0.0, 0.5, 1.0}:
            label = None
        if explicit_state and state in _UNKNOWN_OUTCOMES:
            label = None
        if label is None and raw_label is not None:
            raw_values.setdefault("film_label", raw_label)
            warnings.append("原模型film_label仅保留于raw_values，未将未知/未尝试/非成膜阶段转换为负例。")
        elif label is not None and not explicit_state:
            # Keep legacy numeric previews compatible, without reverse-inferring
            # success/failed or granting eligibility from that old number.
            warnings.append("旧数字film_label为未核验候选值，不据此推断明确outcome_state。")
        out["film_label"] = label
    if raw_values:
        out["raw_values"] = raw_values
    if (out.get("source_locator") or out.get("source_locators") or out.get("field_evidence")
            or out.get("candidate_source_locators")):
        warnings.append("模型提供的来源定位仍待核验；纯文本解析没有可信PDF页映射，不以chunk_index代替页码。")
    if warnings:
        out["extraction_warnings"] = warnings
    return out


# ---------------------------------------------------------------- 设置

def _read_settings() -> dict:
    if not SETTINGS_PATH.is_file():
        return {}
    try:
        obj = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception as exc:
        logger.warning("文献解析设置读取失败（按空处理）: %s", exc)
        return {}


def get_settings(public: bool = True) -> dict:
    """读取设置；public=True 时各类 key 只回显掩码。"""
    s = _read_settings()
    if not public:
        return s
    s = dict(s)
    for field in ("api_key", "embedding_api_key", "vision_api_key"):
        key = str(s.get(field) or "")
        if key:
            s[field] = (key[:6] + "…" + key[-4:]) if len(key) > 12 else "***"
    return s


def save_settings(enabled: bool | None = None, base_url: str | None = None,
                  api_key: str | None = None, model: str | None = None,
                  embedding_provider: str | None = None,
                  embedding_model: str | None = None,
                  embedding_api_key: str | None = None,
                  vision_enabled: bool | None = None,
                  vision_base_url: str | None = None,
                  vision_api_key: str | None = None,
                  vision_model: str | None = None) -> dict:
    """写设置（只改传入字段；key 传掩码则不改）。返回公开设置。"""
    s = _read_settings()
    if enabled is not None:
        s["enabled"] = bool(enabled)
    if base_url is not None:
        s["base_url"] = (base_url or "").strip()
    if api_key is not None and "…" not in api_key and api_key != "***":
        s["api_key"] = api_key.strip()
    if model is not None:
        s["model"] = (model or "").strip()
    if embedding_provider is not None:
        s["embedding_provider"] = embedding_provider.strip()
    if embedding_model is not None:
        s["embedding_model"] = (embedding_model or "").strip()
    if embedding_api_key is not None and "…" not in embedding_api_key \
            and embedding_api_key != "***":
        s["embedding_api_key"] = embedding_api_key.strip()
    # 视觉读图（v1.9.4 方案 B）：独立开关 + 可独立配置端点/key/model，
    # 留空则回退到上面的主解析 LLM 配置（同端点同 key 时无需重复填写）。
    if vision_enabled is not None:
        s["vision_enabled"] = bool(vision_enabled)
    if vision_base_url is not None:
        s["vision_base_url"] = (vision_base_url or "").strip()
    if vision_api_key is not None and "…" not in vision_api_key \
            and vision_api_key != "***":
        s["vision_api_key"] = vision_api_key.strip()
    if vision_model is not None:
        s["vision_model"] = (vision_model or "").strip()
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".tmp")
    tmp.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SETTINGS_PATH)
    return get_settings()


def is_enabled() -> bool:
    s = _read_settings()
    return bool(s.get("enabled")) and bool(s.get("api_key")) \
        and bool(s.get("base_url")) and bool(s.get("model"))


# ---------------------------------------------------------------- 解析

def _chat_once(base_url: str, api_key: str, model: str, prompt: str,
               max_tokens: int) -> dict:
    """单次 OpenAI 兼容 chat 调用。返回
    {"content": str, "reasoning_tokens": int, "finish_reason": str,
     "error": str|None}；网络/解析失败时 error 非空、content 为空串。
    """
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 0.2,
        }).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {api_key}"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            data = json.loads(r.read().decode("utf-8"))
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        usage = data.get("usage") or {}
        details = usage.get("completion_tokens_details") or {}
        return {
            "content": str(msg.get("content") or "").strip(),
            "reasoning_tokens": int(details.get("reasoning_tokens") or 0),
            "finish_reason": str(choice.get("finish_reason") or ""),
            "error": None,
        }
    except Exception as exc:
        logger.warning("文献解析 LLM 调用失败: %s", exc)
        return {"content": "", "reasoning_tokens": 0, "finish_reason": "",
                "error": f"{type(exc).__name__}: {exc}"}


def _chat_ex(base_url: str, api_key: str, model: str, prompt: str,
             max_tokens: int = DEFAULT_MAX_TOKENS) -> tuple[str | None, dict]:
    """带推理预算自适应的 chat 调用。

    返回 (content|None, info)；info 含 max_tokens / expanded / reasoning_tokens
    / finish_reason，供上层在 note 里如实说明「预算已自动扩容」。
    """
    budget = int(max_tokens)
    info: dict = {"max_tokens": budget, "expanded": False}
    last_error = ""
    for _ in range(4):
        r = _chat_once(base_url, api_key, model, prompt, budget)
        if r["content"]:
            info.update({
                "max_tokens": budget,
                "expanded": budget != int(max_tokens),
                "reasoning_tokens": r["reasoning_tokens"],
                "finish_reason": r["finish_reason"],
            })
            return r["content"], info
        last_error = r["error"] or last_error
        info.update({
            "max_tokens": budget,
            "reasoning_tokens": r["reasoning_tokens"],
            "finish_reason": r["finish_reason"],
            "error": r["error"],
        })
        # 网络/接口错误重试无意义；推理吃满预算则翻倍再试
        if r["error"] or budget >= _MAX_TOKENS_CEILING:
            break
        budget = min(budget * 2, _MAX_TOKENS_CEILING)
    if last_error:
        info["error"] = last_error
    return None, info


def _chat(base_url: str, api_key: str, model: str, prompt: str,
          max_tokens: int = DEFAULT_MAX_TOKENS) -> str | None:
    """OpenAI 兼容 chat 调用（薄封装，保测试/调用兼容）；失败返回 None。"""
    return _chat_ex(base_url, api_key, model, prompt, max_tokens)[0]


def _parse_json_array(text: str) -> list[dict] | None:
    m = re.search(r"\[[\s\S]*\]", text or "")
    if not m:
        return None
    try:
        arr = json.loads(m.group(0))
        return arr if isinstance(arr, list) else None
    except Exception:
        return None


def _scan_smiles_candidates(text: str) -> list[dict]:
    """降级兜底：RDKit 正则扫描醛/胺 SMILES 配对候选（无标签，人工补全）。

    令牌会带上前后的括号/标点（SMILES 内部才合法），逐变体尝试解析。
    """
    from rdkit import Chem
    alds, amines, seen = [], [], set()
    for m in _SMILES_TOKEN.finditer(text or ""):
        raw = m.group(0)
        if raw in seen:
            continue
        seen.add(raw)
        mol = None
        for cand in (raw, raw.strip("()[]"), raw.rstrip(".,;:)"),
                     raw.strip("()[]").rstrip(".,;:)")):
            if len(cand) > 400:
                continue
            mol = Chem.MolFromSmiles(cand)
            if mol is not None:
                break
        if mol is None:
            continue
        n_ald = len(mol.GetSubstructMatches(Chem.MolFromSmarts("[CX3H](=O)")))
        n_amine = (len(mol.GetSubstructMatches(
                       Chem.MolFromSmarts("[NX3H2;!$(N[C,S]=O);!$(NO);!$(N=O)]")))
                   + len(mol.GetSubstructMatches(
                       Chem.MolFromSmarts("[NX3H1;!$(N[C,S]=O);!$(NO);!$(N=O)]([#6])[#6]"))))
        if n_ald > 0 and n_amine == 0:
            alds.append(Chem.MolToSmiles(mol))
        elif n_amine > 0 and n_ald == 0:
            amines.append(Chem.MolToSmiles(mol))
    out = []
    for a in alds[:6]:
        for b in amines[:6]:
            out.append(_unreviewed_entry({"group_id": "E1", "kind": "monomer_pair",
                        "ald_smiles": a, "amine_smiles": b,
                        "evidence": "SMILES 正则扫描（需人工核对原文）"}))
            if len(out) >= _MAX_PAIRS_PREVIEW:
                return out
    return out


def parse_text(text: str) -> dict:
    """全维度解析。返回 {"llm_used": bool, "entries": [...], "note": str}。"""
    text = (text or "").strip()
    if not text:
        return {"llm_used": False, "entries": [], "note": "文本为空"}
    if not is_enabled():
        entries = _scan_smiles_candidates(text)
        return {"llm_used": False, "entries": entries,
                "note": "文献解析 LLM 未启用：已降级为 SMILES 正则扫描"
                         "（请在设置页配置后重试获得全维度提取）"}
    s = _read_settings()
    # 全文超长分段（每段独立解析，结果合并去重 group_id 排序）
    chunks = [text[i:i + MAX_TEXT_CHARS]
              for i in range(0, len(text), MAX_TEXT_CHARS)]
    all_entries: list[dict] = []
    expanded_budgets: list[str] = []
    failed_chunks = 0
    for idx, chunk in enumerate(chunks):
        raw, info = _chat_ex(s["base_url"], s["api_key"], s["model"],
                             _PROMPT + chunk)
        if info.get("expanded"):
            expanded_budgets.append(f"{info.get('max_tokens')}")
        if raw is None:
            failed_chunks += 1
            continue
        arr = _parse_json_array(raw)
        if arr is None:
            raw2 = _chat(s["base_url"], s["api_key"], s["model"],
                         _PROMPT + chunk + "\n\n" + _RETRY_PROMPT)
            arr = _parse_json_array(raw2 or "")
        if arr:
            for item in arr:
                if isinstance(item, dict) and item.get("group_id") \
                        and item.get("evidence"):
                    # 多段时给「我们自造的 E1/E2…」加段前缀，避免跨段撞号
                    # （文中真实编号 G1/D3 保持原样）
                    gid = str(item.get("group_id"))
                    if len(chunks) > 1 and re.fullmatch(r"[Ee]\d+", gid):
                        item["group_id"] = f"C{idx + 1}-{gid.upper()}"
                    item["chunk_index"] = idx + 1
                    all_entries.append(_unreviewed_entry(item))
    if not all_entries:
        info_note = ("；LLM 调用失败或返回为空（请检查模型名/额度）"
                     if failed_chunks else
                     "；LLM 有返回但未产出带 group_id+evidence 的条目")
        return {"llm_used": True,
                "entries": _scan_smiles_candidates(text),
                "segments": {"total": len(chunks), "failed": failed_chunks},
                "note": "LLM 解析未产出有效条目：已降级为 SMILES 扫描" + info_note}
    # 去重：同 (group_id, kind, 关键字段) 只留一条
    seen: set[tuple] = set()
    deduped: list[dict] = []
    for e in all_entries:
        key = (str(e.get("group_id")), str(e.get("kind")),
               str(e.get("experiment_event_id") or ""),
               str(e.get("experiment_stage") or ""),
               str(e.get("ald_smiles") or ""), str(e.get("amine_smiles") or ""),
               str(e.get("technique") or ""), str(e.get("evidence") or ""),
               str(e.get("outcome_state") or ""), str(e.get("film_label")),
               json.dumps(e.get("conditions") or {}, ensure_ascii=False, sort_keys=True))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(e)
    deduped.sort(key=lambda e: str(e.get("group_id")))
    note = (f"LLM 解析完成：{len(deduped)} 条"
            f"（{len(set(str(e.get('group_id')) for e in deduped))} 组，"
            f"共 {len(chunks)} 段）")
    if expanded_budgets:
        note += (f"；检测到推理模型：token 预算已自动扩容至 "
                 f"{'/'.join(expanded_budgets)}")
    if failed_chunks:
        note += f"；有 {failed_chunks} 段调用失败（可重试补齐）"
    return {"llm_used": True, "entries": deduped,
            "segments": {"total": len(chunks), "failed": failed_chunks},
            "note": note}


# ---------------------------------------------------------------- 文献级元数据

_META_PROMPT = (
    "你是文献元数据提取助手。阅读下面的文献开头片段，只输出一个 JSON 对象"
    "（不要 markdown 围栏、不要多余文字）：\n"
    '{"title": "完整标题", "authors": ["作者1", "作者2"], '
    '"journal": "期刊名", "year": 2025, "doi": "10.xxxx/xxxx", '
    '"abstract": "摘要原文或前 500 字"}\n'
    "规则：只提取文中明确出现的信息，无法确定的字段留空字符串/空数组/null；"
    "title 用英文原题；doi 只保留 `10.xxxx/...` 形式（不要网址前缀）。\n\n"
    "文献片段：\n"
)

META_MAX_CHARS = 8000


def _parse_json_object(text: str) -> dict | None:
    m = re.search(r"\{[\s\S]*\}", text or "")
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def extract_paper_meta(text: str) -> dict:
    """从文献开头片段提取文献级元数据（title/authors/journal/year/doi/abstract）。

    返回 {"llm_used": bool, "meta": {...}, "note": str}；未启用 LLM 或失败时
    meta 为空 dict（不阻塞条目解析）。
    """
    text = (text or "").strip()
    if not text:
        return {"llm_used": False, "meta": {}, "note": "文本为空"}
    if not is_enabled():
        return {"llm_used": False, "meta": {},
                "note": "文献解析 LLM 未启用：跳过元数据提取"}
    s = _read_settings()
    raw, info = _chat_ex(s["base_url"], s["api_key"], s["model"],
                         _META_PROMPT + text[:META_MAX_CHARS])
    obj = _parse_json_object(raw or "") if raw else None
    if not obj:
        return {"llm_used": True, "meta": {},
                "note": "元数据提取失败（可手动填写或重试）"}
    meta: dict = {}
    title = str(obj.get("title") or "").strip()
    if title:
        meta["title"] = title[:300]
    authors = obj.get("authors")
    if isinstance(authors, list):
        names = [str(a).strip() for a in authors if str(a).strip()]
        if names:
            meta["authors"] = names[:30]
    journal = str(obj.get("journal") or "").strip()
    if journal:
        meta["journal"] = journal[:120]
    year = obj.get("year")
    if isinstance(year, (int, float)) and 1900 <= int(year) <= 2100:
        meta["year"] = int(year)
    elif isinstance(year, str) and year.strip().isdigit() \
            and 1900 <= int(year.strip()) <= 2100:
        meta["year"] = int(year.strip())
    doi = str(obj.get("doi") or "").strip()
    if doi:
        meta["doi"] = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi,
                             flags=re.IGNORECASE)
    abstract = str(obj.get("abstract") or "").strip()
    if abstract:
        meta["abstract"] = abstract[:2000]
    return {"llm_used": True, "meta": meta,
            "note": (f"元数据提取完成：{len(meta)} 个字段" if meta
                     else "元数据提取为空（片段中无明确信息）")}


def test_connection() -> dict:
    """测试连接：返回 {"ok": bool, "message": str}。"""
    if not is_enabled():
        return {"ok": False, "message": "文献解析 LLM 未启用或配置不完整"}
    s = _read_settings()
    reply = _chat(s["base_url"], s["api_key"], s["model"], "回复 OK")
    if reply is None:
        return {"ok": False, "message": "连接失败：请检查 base_url / api_key / model"}
    return {"ok": True, "message": f"连接成功（模型响应 {len(reply)} 字符）"}
