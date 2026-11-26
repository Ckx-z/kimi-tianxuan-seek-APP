/**
 * 「可收起」区域的持久化状态（本批三处收起共用）。
 *
 * 三处收起（全局导航栏 / 科研助手会话列表 / 科研日报卡）都是「一个布尔值 +
 * 写 localStorage」的同一模式，因此抽成一个 hook，避免三份重复实现：
 * - 初始值同步读取 localStorage（首帧即正确，不会先渲染展开态再塌陷 → 无闪烁）；
 * - 变更后写回（`'1'` / `'0'`，沿用现有 `cof.*` 键名习惯）；
 * - 隐私模式 / Electron 受限环境读写失败时静默降级为「仅本次会话生效」。
 *
 * 键名由调用方给出，互不干扰：
 * - `cof.layout.navCollapsed`          全局左侧导航栏
 * - `cof.assistant.sessionsCollapsed`  科研助手左侧会话列表
 * - `cof.assistant.dailyBriefCollapsed` 科研助手顶部日报卡
 */
import { useCallback, useEffect, useState } from 'react';

/** 兼容写法：历史/手工写入的 '1'、'true'、'yes'、'on' 均视为 true */
const TRUE_VALUES = new Set(['1', 'true', 'yes', 'on']);

/** 读取持久化的收起状态（SSR / 读取异常时回退到 fallback） */
export function readCollapsed(storageKey: string, fallback = false): boolean {
  if (typeof window === 'undefined') return fallback;
  try {
    const raw = window.localStorage.getItem(storageKey);
    if (raw === null) return fallback;
    return TRUE_VALUES.has(raw.trim().toLowerCase());
  } catch {
    return fallback; // 隐私模式等读取失败
  }
}

export interface PersistedCollapse {
  /** true = 已收起 */
  collapsed: boolean;
  setCollapsed: (next: boolean) => void;
  toggle: () => void;
}

export function usePersistedCollapse(
  storageKey: string,
  defaultCollapsed = false,
): PersistedCollapse {
  // useState 惰性初始化：首帧就是持久化后的状态，避免「先展开后收起」的闪烁
  const [collapsed, setCollapsed] = useState<boolean>(() =>
    readCollapsed(storageKey, defaultCollapsed),
  );

  useEffect(() => {
    try {
      window.localStorage.setItem(storageKey, collapsed ? '1' : '0');
    } catch {
      /* 隐私模式等写入失败忽略：仅本次会话生效 */
    }
  }, [collapsed, storageKey]);

  const toggle = useCallback(() => setCollapsed((v) => !v), []);

  return { collapsed, setCollapsed, toggle };
}
