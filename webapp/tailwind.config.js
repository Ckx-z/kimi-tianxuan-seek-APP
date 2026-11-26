/** @type {import('tailwindcss').Config} */
module.exports = {
  darkMode: ["class"],
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        border: "hsl(var(--border))",
        input: "hsl(var(--input))",
        ring: "hsl(var(--ring))",
        background: "hsl(var(--background))",
        foreground: "hsl(var(--foreground))",
        primary: {
          DEFAULT: "hsl(var(--primary))",
          foreground: "hsl(var(--primary-foreground))",
        },
        secondary: {
          DEFAULT: "hsl(var(--secondary))",
          foreground: "hsl(var(--secondary-foreground))",
        },
        destructive: {
          DEFAULT: "hsl(var(--destructive) / <alpha-value>)",
          foreground: "hsl(var(--destructive-foreground) / <alpha-value>)",
        },
        muted: {
          DEFAULT: "hsl(var(--muted))",
          foreground: "hsl(var(--muted-foreground))",
        },
        accent: {
          DEFAULT: "hsl(var(--accent))",
          foreground: "hsl(var(--accent-foreground))",
        },
        popover: {
          DEFAULT: "hsl(var(--popover))",
          foreground: "hsl(var(--popover-foreground))",
        },
        card: {
          DEFAULT: "hsl(var(--card))",
          foreground: "hsl(var(--card-foreground))",
        },
        // 紫金主题：金色点缀色系（亮/暗两套在 index.css 通过 CSS 变量切换）
        gold: {
          DEFAULT: "hsl(var(--gold))",
          foreground: "hsl(var(--gold-foreground))",
          muted: "hsl(var(--gold-muted))",
        },
        // 语义三色（v1.3.0 精修版新增：状态反馈统一走 token）
        success: {
          DEFAULT: "hsl(var(--success))",
          foreground: "hsl(var(--success-foreground))",
        },
        warning: {
          DEFAULT: "hsl(var(--warning))",
          foreground: "hsl(var(--warning-foreground))",
        },
        info: {
          DEFAULT: "hsl(var(--info))",
          foreground: "hsl(var(--info-foreground))",
        },
        sidebar: {
          // `DEFAULT` 与显式 `background` 同时提供：布局里写的是
          // `bg-sidebar-background`（需要 background 键才会生成该类），
          // 早期只定义了 DEFAULT → 该类缺失 → 浅色主题下侧栏透明、浅灰字不可读。
          DEFAULT: "hsl(var(--sidebar-background))",
          background: "hsl(var(--sidebar-background))",
          foreground: "hsl(var(--sidebar-foreground))",
          primary: "hsl(var(--sidebar-primary))",
          "primary-foreground": "hsl(var(--sidebar-primary-foreground))",
          accent: "hsl(var(--sidebar-accent))",
          "accent-foreground": "hsl(var(--sidebar-accent-foreground))",
          border: "hsl(var(--sidebar-border))",
          ring: "hsl(var(--sidebar-ring))",
        },
      },
      borderRadius: {
        xl: "calc(var(--radius) + 4px)",
        lg: "var(--radius)",
        md: "calc(var(--radius) - 2px)",
        sm: "calc(var(--radius) - 4px)",
        xs: "calc(var(--radius) - 6px)",
      },
      // 中文字体栈：学术工具气质
      fontFamily: {
        // v1.9.4 UI 革新：**正文/界面改用无衬线**——原 Times+宋体在 12–14px 下
        // 以位图字形渲染、笔画发虚，是「廉价感」的最大来源。中文优先微软雅黑/
        // PingFang，英文优先系统 UI 字体（离线可用，不依赖网络字体）。
        sans: [
          'Inter',
          '"Segoe UI Variable Text"',
          '"Segoe UI"',
          'system-ui',
          '-apple-system',
          '"Microsoft YaHei UI"',
          '"微软雅黑"',
          '"PingFang SC"',
          '"Noto Sans CJK SC"',
          '"Helvetica Neue"',
          'Arial',
          'sans-serif',
        ],
        // 展示体（学术签名）：保留衬线，仅用于页面主标题与少量强调
        display: [
          '"Times New Roman"',
          '"SimSun"',
          '"宋体"',
          '"NSimSun"',
          '"Songti SC"',
          'serif',
        ],
        serif: [
          '"Times New Roman"',
          '"SimSun"',
          '"宋体"',
          '"Songti SC"',
          'serif',
        ],
        // 数据读数（结合能/原子数等）：等宽数字栈（v1.3.0 精修版）
        mono: [
          '"Cascadia Mono"',
          'Consolas',
          '"Courier New"',
          'monospace',
        ],
        // UI 界面字体（v1.5.0 修复：导航/按钮等界面元素禁用宋体衬线，
        // 14px 宋体在 Windows 上以位图字形渲染 + 合成加粗导致发虚模糊）
        ui: [
          '"Segoe UI"',
          'system-ui',
          '-apple-system',
          '"Microsoft YaHei UI"',
          '"微软雅黑"',
          '"PingFang SC"',
          'sans-serif',
        ],
      },
      boxShadow: {
        xs: "0 1px 2px 0 rgb(0 0 0 / 0.05)",
        // 柔和阴影三档（v1.3.0 精修版：带紫味，暖调）
        soft: "var(--shadow-soft)",
        card: "var(--shadow-card)",
        pop: "var(--shadow-pop)",
      },
      keyframes: {
        "accordion-down": {
          from: { height: "0" },
          to: { height: "var(--radix-accordion-content-height)" },
        },
        "accordion-up": {
          from: { height: "var(--radix-accordion-content-height)" },
          to: { height: "0" },
        },
        // v2.20.1：Radix Collapsible 内容的展开/收起高度动画
        // （日报卡的收起过渡；与 accordion-* 同款写法，只是 CSS 变量名不同）
        "collapsible-down": {
          from: { height: "0" },
          to: { height: "var(--radix-collapsible-content-height)" },
        },
        "collapsible-up": {
          from: { height: "var(--radix-collapsible-content-height)" },
          to: { height: "0" },
        },
        "caret-blink": {
          "0%,70%,100%": { opacity: "1" },
          "20%,50%": { opacity: "0" },
        },
      },
      animation: {
        "accordion-down": "accordion-down 0.2s ease-out",
        "accordion-up": "accordion-up 0.2s ease-out",
        // v2.20.1：日报卡收起/展开（Collapsible）
        "collapsible-down": "collapsible-down 0.2s ease-out",
        "collapsible-up": "collapsible-up 0.2s ease-out",
        "caret-blink": "caret-blink 1.25s ease-out infinite",
      },
    },
  },
  plugins: [require("tailwindcss-animate")],
}