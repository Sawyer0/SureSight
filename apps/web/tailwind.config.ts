import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      colors: {
        bg: "rgb(var(--bg-rgb) / <alpha-value>)",
        surface: "rgb(var(--surface-rgb) / <alpha-value>)",
        surfaceSubtle: "rgb(var(--surface-subtle-rgb) / <alpha-value>)",
        line: "rgb(var(--line-rgb) / <alpha-value>)",
        ink: "rgb(var(--ink-rgb) / <alpha-value>)",
        inkMuted: "rgb(var(--ink-muted-rgb) / <alpha-value>)",
        accent: "rgb(var(--accent-rgb) / <alpha-value>)",
        accentSoft: "rgb(var(--accent-soft-rgb) / <alpha-value>)",
        accentInk: "rgb(var(--accent-ink-rgb) / <alpha-value>)",
        statusOk: "rgb(var(--status-ok-rgb) / <alpha-value>)",
        statusOkSoft: "rgb(var(--status-ok-soft-rgb) / <alpha-value>)",
        statusWarn: "rgb(var(--status-warn-rgb) / <alpha-value>)",
        statusWarnSoft: "rgb(var(--status-warn-soft-rgb) / <alpha-value>)",
        statusDanger: "rgb(var(--status-danger-rgb) / <alpha-value>)",
        statusDangerSoft: "rgb(var(--status-danger-soft-rgb) / <alpha-value>)",
        focusRing: "rgb(var(--focus-ring-rgb) / <alpha-value>)",
        paper: "rgb(var(--bg-rgb) / <alpha-value>)",
        panel: "rgb(var(--surface-rgb) / <alpha-value>)",
        warning: "rgb(var(--status-warn-rgb) / <alpha-value>)",
        danger: "rgb(var(--status-danger-rgb) / <alpha-value>)",
      },
      fontFamily: {
        sans: ["var(--font-sans)", "system-ui", "-apple-system", "sans-serif"],
      },
      borderRadius: {
        card: "20px",
        control: "12px",
        pill: "9999px",
      },
      minHeight: {
        touch: "48px",
      },
      minWidth: {
        touch: "48px",
      },
      boxShadow: {
        card: "var(--shadow-card)",
        nav: "var(--shadow-nav)",
      },
      transitionTimingFunction: {
        out: "cubic-bezier(0.23, 1, 0.32, 1)",
      },
    },
  },
  plugins: [],
};

export default config;
