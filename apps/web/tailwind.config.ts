import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      colors: {
        bg: "var(--bg)",
        surface: "var(--surface)",
        surfaceSubtle: "var(--surface-subtle)",
        line: "var(--line)",
        ink: "var(--ink)",
        inkMuted: "var(--ink-muted)",
        accent: "var(--accent)",
        accentSoft: "var(--accent-soft)",
        accentInk: "var(--accent-ink)",
        statusOk: "var(--status-ok)",
        statusOkSoft: "var(--status-ok-soft)",
        statusWarn: "var(--status-warn)",
        statusWarnSoft: "var(--status-warn-soft)",
        statusDanger: "var(--status-danger)",
        statusDangerSoft: "var(--status-danger-soft)",
        focusRing: "var(--focus-ring)",
        paper: "var(--bg)",
        panel: "var(--surface)",
        warning: "var(--status-warn)",
        danger: "var(--status-danger)",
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
