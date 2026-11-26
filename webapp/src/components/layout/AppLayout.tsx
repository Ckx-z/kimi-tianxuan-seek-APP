/**
 * 应用整体布局：左侧固定导航栏（紫金主题）+ 右侧内容区
 * 所有路由页面通过 <Outlet /> 渲染在内容区
 * v1.0.0：新增「工具箱」父级分组（查询打分 / 批量排序 / DFT 计算），可展开收起
 * v2.20.1：**左侧导航栏可整体收起**——收起后保留 64px 窄图标栏（只有图标 +
 *   title 悬停提示），展开恢复 240px；状态持久化在 `cof.layout.navCollapsed`。
 *   收起态下「工具箱」分组自动摊平成 3 个图标链接，保证子路由仍可进入且
 *   当前路由高亮正确（详见 TOOLBOX_ITEMS 渲染分支）。
 */
import { useEffect, useState } from 'react';
import { Link, NavLink, Outlet, useLocation } from 'react-router';
import {
  Home,
  Search,
  BarChart3,
  BookOpen,
  Atom,
  FlaskConical,
  Lightbulb,
  Bot,
  Star,
  Settings,
  Moon,
  Sun,
  Toolbox,
  ChevronDown,
  ChevronRight,
  AlertTriangle,
  NotebookPen,
  PanelLeftClose,
  PanelLeftOpen,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { useTheme } from '@/hooks/use-theme';
import { useDensity } from '@/hooks/use-density';
import { useFontStyle } from '@/hooks/use-font';
import { usePersistedCollapse } from '@/hooks/use-persisted-collapse';
import DftGlobalChip from '@/components/dft/DftGlobalChip';

/** preload 暴露的版本不一致事件 payload（浏览器 dev 模式下无此 API） */
interface BackendVersionMismatchPayload {
  backendVersion: string;
  appVersion: string;
}
interface VersionHandshakeApi {
  onBackendVersionMismatch(cb: (payload: BackendVersionMismatchPayload) => void): () => void;
}
function getVersionHandshake(): VersionHandshakeApi | undefined {
  return (window as unknown as { updater?: VersionHandshakeApi }).updater;
}

// 主导航项（首页与工具箱分组单独渲染；设置单独放在侧栏底部）
const NAV_ITEMS = [
  { to: '/assistant', label: '科研助手', icon: Bot },
  { to: '/knowledge', label: '文献与知识', icon: BookOpen },
  { to: '/records', label: '实验记录', icon: FlaskConical },
  { to: '/diary', label: '科研日记', icon: NotebookPen },
  { to: '/iterate', label: '方案迭代', icon: Lightbulb },
  { to: '/mine', label: '我的', icon: Star },
];

// 「工具箱」子菜单（原 /query /batch 迁入；旧路径由路由层重定向兼容）
const TOOLBOX_ITEMS = [
  { to: '/toolbox/query', label: '查询打分', icon: Search },
  { to: '/toolbox/batch', label: '批量排序', icon: BarChart3 },
  { to: '/toolbox/dft', label: 'DFT 计算', icon: Atom },
];

/** 导航链接通用样式（激活态紫金高亮）。
 *  v1.5.0 修复：文字发虚模糊——原 /70 透明度 + font-medium 合成加粗叠加
 *  宋体衬线位图字形导致；改为 /90 透明度，配合侧栏 font-ui 抗锯齿。
 *  v2.20.1：新增 collapsed 参数——收起态下链接变为「纯图标 + 居中」，
 *  激活态高亮（bg-sidebar-accent + 金色内阴影）在两种形态下完全一致。 */
function navLinkClass({ isActive }: { isActive: boolean }, collapsed = false) {
  return cn(
    'flex items-center rounded-lg text-sm font-medium transition-colors',
    collapsed ? 'justify-center px-0 py-2.5' : 'gap-3 px-3 py-2.5',
    isActive
      ? 'bg-sidebar-accent text-sidebar-accent-foreground shadow-[inset_2px_0_0_0_hsl(var(--gold))]'
      : 'text-sidebar-foreground/90 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground',
  );
}

export default function AppLayout() {
  const { theme, toggleTheme } = useTheme();
  // v1.9.3 界面密度：布局常驻，负责把 data-density 挂到文档根（设置页负责切换）
  const { density } = useDensity();
  // v1.9.4 界面字体风格：同理，常驻布局负责应用 data-font
  const { fontStyle } = useFontStyle();
  const location = useLocation();
  // 子路由激活时父分组保持高亮；旧路径（/query /batch）重定向前也兜底算入
  const toolboxActive =
    location.pathname.startsWith('/toolbox') ||
    location.pathname === '/query' ||
    location.pathname === '/batch';
  const [toolboxOpen, setToolboxOpen] = useState(true);
  // v2.20.1：导航栏整体收起/展开（localStorage 持久化，刷新与重启后保持）
  const nav = usePersistedCollapse('cof.layout.navCollapsed');
  // 后端/界面版本不一致（主进程握手事件）→ 页面顶部红色横幅
  const [versionMismatch, setVersionMismatch] = useState<BackendVersionMismatchPayload | null>(null);

  useEffect(() => {
    const api = getVersionHandshake();
    if (!api) return; // 浏览器 dev 模式无 preload，跳过
    return api.onBackendVersionMismatch(setVersionMismatch);
  }, []);

  return (
    <div className="flex min-h-screen bg-background" data-density={density}
         data-font-style={fontStyle}>
      {/* 后端版本握手失败横幅：固定置顶，指引用户完全退出后重开 */}
      {versionMismatch && (
        <div className="fixed inset-x-0 top-0 z-50 flex items-center justify-center gap-2 bg-destructive px-4 py-2 text-sm font-medium text-destructive-foreground shadow-md">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>
            后端版本 (v{versionMismatch.backendVersion}) 与界面版本 (v{versionMismatch.appVersion})
            不一致，请完全退出软件后重新打开
          </span>
        </div>
      )}
      {/* 左侧固定导航栏（font-ui：界面元素用 UI 字体，避免宋体 14px 发虚）
          v2.20.1：w-60（240px）↔ w-16（64px）窄图标栏，宽度过渡 200ms 无闪烁 */}
      <aside
        id="app-sidebar-nav"
        aria-label="主导航栏"
        data-nav-collapsed={nav.collapsed ? '1' : '0'}
        className={cn(
          'fixed inset-y-0 left-0 z-30 flex flex-col bg-sidebar-background font-ui text-sidebar-foreground antialiased',
          'transition-[width] duration-200 ease-out motion-reduce:transition-none',
          nav.collapsed ? 'w-16' : 'w-60',
        )}
      >
        {/* Logo 区（收起时只留「C」徽标 + 展开按钮；展开时显示完整标题 + 收起按钮） */}
        <div className={cn('pb-4 pt-6', nav.collapsed ? 'px-2' : 'px-5')}>
          <div
            className={cn(
              'flex items-center gap-2.5',
              nav.collapsed && 'flex-col gap-3',
            )}
          >
            <div
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg gradient-royal text-base font-bold text-white"
              title="COF 科研助手 · 机器学习实验平台"
            >
              C
            </div>
            {!nav.collapsed && (
              <div>
                <div className="text-base font-semibold tracking-wide">COF 科研助手</div>
              </div>
            )}
          </div>

          {/* 收起/展开按钮（图标 + title + aria-expanded，两种形态下都清晰可见） */}
          <button
            type="button"
            onClick={nav.toggle}
            aria-expanded={!nav.collapsed}
            aria-controls="app-sidebar-nav"
            aria-label={nav.collapsed ? '展开左侧导航栏' : '收起左侧导航栏'}
            title={nav.collapsed ? '展开左侧导航栏' : '收起左侧导航栏'}
            className={cn(
              'mt-3 flex w-full items-center rounded-lg py-1.5 text-xs text-sidebar-foreground/70',
              'transition-colors hover:bg-sidebar-accent/50 hover:text-sidebar-foreground',
              'focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-gold',
              nav.collapsed ? 'justify-center px-0' : 'gap-2 px-2',
            )}
          >
            {nav.collapsed ? (
              <PanelLeftOpen className="h-4 w-4 shrink-0" />
            ) : (
              <>
                <PanelLeftClose className="h-4 w-4 shrink-0" />
                <span className="flex-1 text-left">收起导航</span>
              </>
            )}
          </button>

        </div>

        {/* 主导航 */}
        <nav
          className={cn(
            'flex-1 space-y-1 overflow-y-auto overflow-x-hidden py-2',
            nav.collapsed ? 'px-2' : 'px-3',
          )}
        >
          {/* 首页固定在分组之上 */}
          <NavLink
            to="/"
            end
            className={(state) => navLinkClass(state, nav.collapsed)}
            title={nav.collapsed ? '首页' : undefined}
          >
            <Home className="h-4 w-4 shrink-0" />
            <span className={cn(nav.collapsed && 'sr-only')}>首页</span>
          </NavLink>

          {NAV_ITEMS.map(({ to, label, icon: Icon }) => {
            const isActive = location.pathname === to || (to === '/knowledge' && location.pathname === '/reading');
            return (
              <Link
                key={to}
                to={to}
                aria-current={isActive ? 'page' : undefined}
                className={navLinkClass({ isActive }, nav.collapsed)}
                title={nav.collapsed ? label : undefined}
              >
                <Icon className="h-4 w-4 shrink-0" />
                <span className={cn(nav.collapsed && 'sr-only')}>{label}</span>
              </Link>
            );
          })}

          {nav.collapsed ? (
            /* 收起态：工具箱分组摊平为 3 个图标链接（父级按钮无处放子菜单，
               摊平后子路由仍可进入，且各自的路由高亮依旧生效） */
            <div className="space-y-1 border-y border-sidebar-border/60 py-1">
              {TOOLBOX_ITEMS.map(({ to, label, icon: Icon }) => (
                <NavLink
                  key={to}
                  to={to}
                  className={(state) => navLinkClass(state, true)}
                  title={label}
                >
                  <Icon className="h-4 w-4 shrink-0" />
                  <span className="sr-only">{label}</span>
                </NavLink>
              ))}
            </div>
          ) : (
            /* 展开态：可展开/收起的父级分组（保持原有行为） */
            <div className="mt-2 border-t border-sidebar-border/60 pt-2">
              <button
                type="button"
                onClick={() => setToolboxOpen((v) => !v)}
                aria-expanded={toolboxOpen}
                className={cn(
                  'flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium transition-colors',
                  toolboxActive
                    ? 'text-sidebar-accent-foreground'
                    : 'text-sidebar-foreground/90 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground',
                )}
              >
                <Toolbox className="h-4 w-4 shrink-0" />
                <span className="flex-1 text-left">工具箱</span>
                {toolboxOpen ? (
                  <ChevronDown className="h-3.5 w-3.5 shrink-0 opacity-60" />
                ) : (
                  <ChevronRight className="h-3.5 w-3.5 shrink-0 opacity-60" />
                )}
              </button>
              {toolboxOpen && (
                <div className="mt-1 space-y-1">
                  {TOOLBOX_ITEMS.map(({ to, label, icon: Icon }) => (
                    <NavLink
                      key={to}
                      to={to}
                      className={(state) => cn(navLinkClass(state), 'pl-10')}
                    >
                      <Icon className="h-4 w-4 shrink-0" />
                      <span className="flex-1">{label}</span>
                    </NavLink>
                  ))}
                </div>
              )}
            </div>
          )}

        </nav>

        {/* 底部：暗色切换 + 设置 */}
        <div
          className={cn(
            'space-y-1 border-t border-sidebar-border py-3',
            nav.collapsed ? 'px-2' : 'px-3',
          )}
        >
          <button
            type="button"
            onClick={toggleTheme}
            aria-label={theme === 'dark' ? '切换到浅色模式' : '切换到暗色模式'}
            title={theme === 'dark' ? '切换到浅色模式' : '切换到暗色模式'}
            className={cn(
              'flex w-full items-center rounded-lg py-2.5 text-sm font-medium text-sidebar-foreground/90',
              'transition-colors hover:bg-sidebar-accent/50 hover:text-sidebar-foreground',
              nav.collapsed ? 'justify-center px-0' : 'gap-3 px-3',
            )}
          >
            {theme === 'dark' ? (
              <Sun className="h-4 w-4 shrink-0" />
            ) : (
              <Moon className="h-4 w-4 shrink-0" />
            )}
            <span className={cn(nav.collapsed && 'sr-only')}>
              {theme === 'dark' ? '浅色模式' : '暗色模式'}
            </span>
          </button>
          <NavLink
            to="/settings"
            className={(state) => navLinkClass(state, nav.collapsed)}
            title={nav.collapsed ? '设置' : undefined}
          >
            <Settings className="h-4 w-4 shrink-0" />
            <span className={cn(nav.collapsed && 'sr-only')}>设置</span>
          </NavLink>
        </div>
      </aside>

      {/* 右侧内容区（左边距随导航栏收起同步过渡，避免布局跳动） */}
      <main
        className={cn(
          'flex-1 transition-[margin] duration-200 ease-out motion-reduce:transition-none',
          nav.collapsed ? 'ml-16' : 'ml-60',
        )}
      >
        <div key={location.pathname}
             className="page-enter mx-auto w-full max-w-[1800px] px-6 py-6">
          <Outlet />
        </div>
      </main>

      {/* DFT 全局任务悬浮徽标（所有页面可见，跨页进度 + 完成通知入口） */}
      <DftGlobalChip />
    </div>
  );
}
