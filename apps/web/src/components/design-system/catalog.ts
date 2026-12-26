import type { IconName } from "@/components/ui/Icon";
import type { MascotPose } from "@/components/ui/Mascot";
import type { palette } from "@/shared/design-tokens";
import { strings } from "@/strings";

export const ICON_NAMES: ReadonlyArray<IconName> = [
  "home",
  "activity",
  "setup",
  "settings",
  "link",
  "camera",
  "cameraOff",
  "package",
  "sun",
  "moon",
  "monitor",
  "check",
  "alert",
  "refresh",
  "copy",
  "chevronDown",
  "chevronRight",
  "video",
  "shield",
  "bell",
  "logOut",
  "logIn",
  "trash",
  "sparkles",
  "lightbulb",
  "externalLink",
];

export type MascotCatalogEntry = Readonly<{
  pose: MascotPose;
  animationClass: string;
  duration: string;
  alt: string;
  usage: string;
}>;

export const MASCOT_POSES: ReadonlyArray<MascotCatalogEntry> = [
  {
    pose: "wave",
    animationClass: "mascot-wave",
    duration: "2.6s",
    alt: strings.mascotAltWave,
    usage: "Hero greeting, unlinked onboarding, waitlist confirmation",
  },
  {
    pose: "clear",
    animationClass: "mascot-breathe",
    duration: "3.6s",
    alt: strings.mascotAltClear,
    usage: "All cameras healthy, empty states",
  },
  {
    pose: "package",
    animationClass: "mascot-package",
    duration: "2.4s",
    alt: strings.mascotAltPackage,
    usage: "Package Waiting spotlight and feature card",
  },
  {
    pose: "lantern",
    animationClass: "mascot-lantern",
    duration: "3.4s",
    alt: strings.mascotAltLantern,
    usage: "Needs light state, link setup, bottom CTA",
  },
  {
    pose: "zzz",
    animationClass: "mascot-sleep",
    duration: "4.2s",
    alt: strings.mascotAltZzz,
    usage: "Quiet hours or idle rest state (app only)",
  },
  {
    pose: "inspect",
    animationClass: "mascot-inspect",
    duration: "3.8s",
    alt: strings.mascotAltInspect,
    usage: "Attention needed or Ask Pip feature card",
  },
  {
    pose: "lost",
    animationClass: "mascot-lost",
    duration: "4.2s",
    alt: strings.mascotAltLost,
    usage: "404 / not-found pages",
  },
];

export type ColorTokenKey = keyof (typeof palette)["light"];

export const COLOR_TOKEN_META: ReadonlyArray<{
  key: ColorTokenKey;
  cssVar: string;
  rgbVar: string;
  usage: string;
}> = [
  { key: "bg", cssVar: "--bg", rgbVar: "--bg-rgb", usage: "Page canvas background" },
  { key: "surface", cssVar: "--surface", rgbVar: "--surface-rgb", usage: "Cards, inputs, elevated panels" },
  { key: "surfaceSubtle", cssVar: "--surface-subtle", rgbVar: "--surface-subtle-rgb", usage: "Subtle cards, hover fills, skeletons" },
  { key: "line", cssVar: "--line", rgbVar: "--line-rgb", usage: "Dividers and borders" },
  { key: "ink", cssVar: "--ink", rgbVar: "--ink-rgb", usage: "Primary text and headings" },
  { key: "inkMuted", cssVar: "--ink-muted", rgbVar: "--ink-muted-rgb", usage: "Secondary copy and metadata" },
  { key: "accent", cssVar: "--accent", rgbVar: "--accent-rgb", usage: "Primary actions and active links" },
  { key: "accentSoft", cssVar: "--accent-soft", rgbVar: "--accent-soft-rgb", usage: "Active nav pills and soft highlights" },
  { key: "accentInk", cssVar: "--accent-ink", rgbVar: "--accent-ink-rgb", usage: "Text on solid accent buttons" },
  { key: "statusOk", cssVar: "--status-ok", rgbVar: "--status-ok-rgb", usage: "Healthy / connected text" },
  { key: "statusOkSoft", cssVar: "--status-ok-soft", rgbVar: "--status-ok-soft-rgb", usage: "Retained soft highlight token" },
  { key: "statusWarn", cssVar: "--status-warn", rgbVar: "--status-warn-rgb", usage: "Needs light / package waiting text" },
  { key: "statusWarnSoft", cssVar: "--status-warn-soft", rgbVar: "--status-warn-soft-rgb", usage: "Package Waiting spotlight fill" },
  { key: "statusDanger", cssVar: "--status-danger", rgbVar: "--status-danger-rgb", usage: "Offline / error / destructive text" },
  { key: "statusDangerSoft", cssVar: "--status-danger-soft", rgbVar: "--status-danger-soft-rgb", usage: "Danger button / Danger Zone fill" },
  { key: "focusRing", cssVar: "--focus-ring", rgbVar: "--focus-ring-rgb", usage: "2.5px keyboard focus outline" },
];

export const CONTRAST_PAIRS: ReadonlyArray<{
  label: string;
  fg: ColorTokenKey;
  bg: ColorTokenKey;
}> = [
  { label: "ink on bg", fg: "ink", bg: "bg" },
  { label: "inkMuted on bg", fg: "inkMuted", bg: "bg" },
  { label: "ink on surface", fg: "ink", bg: "surface" },
  { label: "accent on bg", fg: "accent", bg: "bg" },
  { label: "accentInk on accent", fg: "accentInk", bg: "accent" },
  { label: "statusOk on bg", fg: "statusOk", bg: "bg" },
  { label: "statusWarn on bg", fg: "statusWarn", bg: "bg" },
  { label: "statusDanger on bg", fg: "statusDanger", bg: "bg" },
  { label: "statusOk on statusOkSoft", fg: "statusOk", bg: "statusOkSoft" },
  { label: "statusWarn on statusWarnSoft", fg: "statusWarn", bg: "statusWarnSoft" },
  { label: "statusDanger on statusDangerSoft", fg: "statusDanger", bg: "statusDangerSoft" },
];

export const SCENE_SWATCHES: ReadonlyArray<{
  cssVar: string;
  light: string;
  dark: string;
  usage: string;
}> = [
  { cssVar: "--scene-moon-glow", light: "#DCE4F5", dark: "#4A5F94", usage: "Top-right sky glow (0.42 opacity)" },
  { cssVar: "--scene-lantern-glow", light: "#F5E0C4", dark: "#E09342", usage: "Warm mid-page glow (0.45 light / 0.16 dark)" },
  { cssVar: "--scene-star", light: "transparent", dark: "#DCE5F7", usage: "Subtle sky stars (dark mode only)" },
  { cssVar: "--scene-hill", light: "#ECE8E0", dark: "#1C2230", usage: "Far woodland ridge" },
  { cssVar: "--scene-pine-far", light: "#E5E0D6", dark: "#232B3D", usage: "Back pine silhouettes" },
  { cssVar: "--scene-pine-mid", light: "#DED8CE", dark: "#1D2434", usage: "Mid pine silhouettes" },
  { cssVar: "--scene-pine-near", light: "#D7D0C4", dark: "#19202E", usage: "Front pine silhouettes" },
  { cssVar: "--scene-ridge-front", light: "#E9E4DC", dark: "#11141B", usage: "Foreground ridge" },
];

export const TYPE_SCALE: ReadonlyArray<{
  name: string;
  className: string;
  spec: string;
  sample: string;
}> = [
  { name: "Display / h1", className: "text-3xl font-bold tracking-tight sm:text-4xl", spec: "30px -> 36px, 700, -0.025em, balance", sample: "Be sure your cameras can see." },
  { name: "Section / h2", className: "text-2xl font-bold tracking-tight", spec: "24px, 700, -0.025em, balance", sample: "Camera snapshots" },
  { name: "Card / h3", className: "text-lg font-bold tracking-tight", spec: "18px, 700, -0.025em", sample: "Package Waiting" },
  { name: "Body", className: "text-base leading-7", spec: "16px, 400, 1.75, pretty", sample: "Pip watches your cameras and speaks up when a view drops." },
  { name: "Small / Meta", className: "text-sm leading-6 text-inkMuted", spec: "14px, 400, 1.5", sample: "Checked 2 min ago · Home time zone: America/New_York" },
  { name: "Tabular Numerals", className: "text-sm font-semibold tabular-nums", spec: "14px, 600, font-variant-numeric: tabular-nums", sample: "2 of 2 online · 11:05 AM · 04:20" },
  { name: "Micro / Nav Tab", className: "text-[11px] font-semibold", spec: "11px, 600 (mobile bottom dock only)", sample: "Alerts · Setup · Settings" },
];

export type SeoPlaybookEntry = Readonly<{
  item: string;
  target: string;
  status: "Missing" | "Partial" | "Done";
}>;

export const SEO_PLAYBOOK: ReadonlyArray<SeoPlaybookEntry> = [
  {
    item: "Target search intent",
    target: "Camera health alerts, offline camera monitor, package waiting alert, doorbell camera watchdog",
    status: "Partial",
  },
  {
    item: "Title & meta formula",
    target: "50-60 char title (<Primary benefit> - SureSight), 140-155 char description with one concrete CTA",
    status: "Partial",
  },
  {
    item: "Canonical URLs",
    target: "<link rel=\"canonical\" href=\"https://suresight.app/...\"> on every public landing page",
    status: "Missing",
  },
  {
    item: "Open Graph & social card",
    target: "og:title, og:description, og:image (1200x630 PNG), og:url, twitter:card=summary_large_image",
    status: "Missing",
  },
  {
    item: "sitemap.xml",
    target: "List /, /privacy.html, /support.html, /terms.html with <lastmod>; exclude 404 & unsubscribe",
    status: "Missing",
  },
  {
    item: "robots.txt",
    target: "Allow public landing pages + Sitemap URL; Disallow / on app.suresight.app",
    status: "Missing",
  },
  {
    item: "Structured data (JSON-LD)",
    target: "SoftwareApplication + FAQPage schema on index.html for rich search snippets",
    status: "Missing",
  },
  {
    item: "Core Web Vitals & media",
    target: "LCP < 2.5s, CLS < 0.1, INP < 200ms; self-hosted .woff2, lazy below-fold images, explicit width/height",
    status: "Partial",
  },
  {
    item: "Internal links & headings",
    target: "One <h1> per page, descriptive alt text, footer links to Support, Privacy, and Terms",
    status: "Done",
  },
];

export type RouteSeoEntry = Readonly<{
  surface: "app" | "landing";
  route: string;
  navChrome: string;
  currentRobots: string;
  targetRobots: "noindex, nofollow" | "index, follow";
  descriptionStatus: string;
}>;

export const ROUTE_SEO_MATRIX: ReadonlyArray<RouteSeoEntry> = [
  { surface: "app", route: "/", navChrome: "Rail / Dock", currentRobots: "Unset", targetRobots: "noindex, nofollow", descriptionStatus: "Root layout" },
  { surface: "app", route: "/login", navChrome: "Hidden", currentRobots: "Unset", targetRobots: "noindex, nofollow", descriptionStatus: "Root layout" },
  { surface: "app", route: "/link", navChrome: "Rail / Dock (desktop)", currentRobots: "Unset", targetRobots: "noindex, nofollow", descriptionStatus: "Root layout" },
  { surface: "app", route: "/activity", navChrome: "Rail / Dock", currentRobots: "Unset", targetRobots: "noindex, nofollow", descriptionStatus: "Root layout" },
  { surface: "app", route: "/setup", navChrome: "Rail / Dock", currentRobots: "Unset", targetRobots: "noindex, nofollow", descriptionStatus: "Root layout" },
  { surface: "app", route: "/settings", navChrome: "Rail / Dock", currentRobots: "Unset", targetRobots: "noindex, nofollow", descriptionStatus: "Root layout" },
  { surface: "app", route: "/confirm/[id]", navChrome: "Hidden", currentRobots: "Unset", targetRobots: "noindex, nofollow", descriptionStatus: "Root layout" },
  { surface: "app", route: "/live/[link_token]", navChrome: "Rail / Dock", currentRobots: "Unset", targetRobots: "noindex, nofollow", descriptionStatus: "Root layout" },
  { surface: "app", route: "/design-system", navChrome: "Dev only (404 in prod)", currentRobots: "noindex, nofollow", targetRobots: "noindex, nofollow", descriptionStatus: "Route metadata" },
  { surface: "landing", route: "/ (index.html)", navChrome: "Sticky transparent", currentRobots: "Unset", targetRobots: "index, follow", descriptionStatus: "Present (no og/canonical)" },
  { surface: "landing", route: "/privacy.html", navChrome: "Sticky transparent", currentRobots: "Unset", targetRobots: "index, follow", descriptionStatus: "Present (no og/canonical)" },
  { surface: "landing", route: "/support.html", navChrome: "Sticky transparent", currentRobots: "Unset", targetRobots: "index, follow", descriptionStatus: "Present (no og/canonical)" },
  { surface: "landing", route: "/terms.html", navChrome: "Sticky transparent", currentRobots: "Unset", targetRobots: "index, follow", descriptionStatus: "Present (no og/canonical)" },
  { surface: "landing", route: "/unsubscribe.html", navChrome: "Minimal + no-referrer", currentRobots: "Unset", targetRobots: "noindex, nofollow", descriptionStatus: "Missing" },
  { surface: "landing", route: "/404.html", navChrome: "Minimal", currentRobots: "Unset", targetRobots: "noindex, nofollow", descriptionStatus: "Missing" },
];

export type DriftItem = Readonly<{
  title: string;
  area: string;
  detail: string;
}>;

export const DRIFT_ITEMS: ReadonlyArray<DriftItem> = [
  {
    title: "Motion duration mismatch",
    area: "Tokens",
    detail: "design-tokens.ts uses durationMs: 180 / pressDurationMs: 120, while landing/styles.css uses --duration-fast: 160ms.",
  },
  {
    title: "Card shadow mismatch",
    area: "Elevation",
    detail: "globals.css uses 0 6px 20px rgb(30 34 43 / 5%) (light) and 0 8px 24px rgb(0 0 0 / 22%) (dark); landing/styles.css uses 0 8px 24px / 0.04 and 0 10px 28px / 0.2.",
  },
  {
    title: "Mobile dock omits /link",
    area: "Navigation",
    detail: "DESKTOP_NAV has 5 items (includes Cameras /link), while MOBILE_TABS has 4 (Home, Alerts, Setup, Settings).",
  },
  {
    title: "Legacy brand name in strings.ts",
    area: "Copy",
    detail: "ringSelectionLoading, ringSelectionNoCameras, and ringSelectionUncovered still reference \"Ring\" in user-facing app copy.",
  },
  {
    title: "Off-token BrandLockup background",
    area: "Color",
    detail: "Both AppShell.tsx and landing/styles.css use literal #FAF8F5 for the icon frame instead of --bg (#F8F7F4) or --surface (#FFFFFF).",
  },
  {
    title: "Mascot SSR season flash",
    area: "Runtime",
    detail: "Mascot.tsx initializes with a fixed 2026-06-01 neutral season before switching in useEffect, briefly flashing neutral in Dec/Jan.",
  },
  {
    title: "InlineAlert missing neutral tone",
    area: "Components",
    detail: "InlineAlert supports ok, warn, danger, and accent; neutral is available on StatusBadge only. Field, TextInput, and Checkbox wrappers are now added (existing screens not migrated yet).",
  },
  {
    title: "SEO meta gaps",
    area: "SEO",
    detail: "apps/web/src/app/layout.tsx lacks global robots: noindex, nofollow. Landing pages lack og:*, canonical, and robots tags; 404.html and unsubscribe.html lack meta descriptions.",
  },
  {
    title: "Duplicated CSS tokens",
    area: "Architecture",
    detail: "apps/web/landing/styles.css duplicates palette, radii, shadows, and woodland SVG values from globals.css and design-tokens.ts with no sync check.",
  },
];
