import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: { extend: { colors: { ink: "#172d31", paper: "#f4f7f4", panel: "#ffffff", accent: "#176b61", accentSoft: "#e4f1ed", warning: "#9b4d16", danger: "#a13e3e", line: "#d9e2de" }, minHeight: { touch: "48px" }, boxShadow: { card: "0 12px 36px rgb(23 45 49 / 8%)" } } },
  plugins: [],
};

export default config;
