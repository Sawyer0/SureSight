"use client";

import type { ReactNode } from "react";
import { BrandLockup, DESKTOP_NAV, MOBILE_TABS } from "@/components/shell/AppShell";
import { ThemeToggle } from "@/components/shell/ThemeToggle";
import { Button, buttonClasses } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Checkbox } from "@/components/ui/Checkbox";
import { EmptyState } from "@/components/ui/EmptyState";
import { Field, fieldErrorId, fieldHintId } from "@/components/ui/Field";
import { Icon } from "@/components/ui/Icon";
import { InlineAlert } from "@/components/ui/InlineAlert";
import { Skeleton } from "@/components/ui/Skeleton";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { TextInput } from "@/components/ui/TextInput";
import { motion, palette, radii, spacing } from "@/shared/design-tokens";
import { getMascotAssetSrc, resolveMascotSeason } from "@/shared/mascot-season";
import { strings } from "@/strings";
import {
  COLOR_TOKEN_META,
  CONTRAST_PAIRS,
  DRIFT_ITEMS,
  ICON_NAMES,
  MASCOT_POSES,
  ROUTE_SEO_MATRIX,
  SCENE_SWATCHES,
  SEO_PLAYBOOK,
  TYPE_SCALE,
} from "./catalog";
import { contrastRatio, formatContrastRatio } from "./contrast";
import { ThemeSpecimen } from "./ThemeSpecimen";

const NEUTRAL_SEASON = resolveMascotSeason(new Date(Date.UTC(2026, 5, 1)));
const HOLIDAY_SEASON = resolveMascotSeason(new Date(Date.UTC(2026, 11, 15)));

const JUMP_LINKS: ReadonlyArray<{ href: string; label: string }> = [
  { href: "#tokens", label: "Tokens" },
  { href: "#type", label: "Type & Math" },
  { href: "#buttons", label: "Buttons" },
  { href: "#cards", label: "Cards" },
  { href: "#badges", label: "Badges & Alerts" },
  { href: "#icons", label: "Icons" },
  { href: "#pip", label: "Pip" },
  { href: "#forms", label: "Forms" },
  { href: "#states", label: "Loading & Empty" },
  { href: "#navigation", label: "Navigation" },
  { href: "#seo", label: "SEO & Routes" },
  { href: "#drift", label: "Drift" },
];

function SheetSection({
  id,
  title,
  description,
  children,
}: {
  id: string;
  title: string;
  description?: string;
  children: ReactNode;
}) {
  return (
    <section aria-labelledby={`${id}-heading`} className="scroll-mt-8 border-t border-line pt-10" id={id}>
      <h2 className="text-2xl font-bold tracking-tight text-ink" id={`${id}-heading`}>
        {title}
      </h2>
      {description !== undefined && (
        <p className="mt-1.5 max-w-3xl text-sm leading-6 text-inkMuted">{description}</p>
      )}
      <div className="mt-5">{children}</div>
    </section>
  );
}

function DualThemeRow({ render }: { render: (theme: "light" | "dark") => ReactNode }) {
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <ThemeSpecimen theme="light">{render("light")}</ThemeSpecimen>
      <ThemeSpecimen theme="dark">{render("dark")}</ThemeSpecimen>
    </div>
  );
}

function ButtonSpecimen() {
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2.5">
        <Button variant="primary">Save</Button>
        <Button variant="secondary">Cancel</Button>
        <Button variant="danger">Delete</Button>
        <Button variant="ghost">Skip</Button>
      </div>
      <div className="flex flex-wrap items-center gap-2.5">
        <Button variant="primary">
          <Icon name="link" size={15} strokeWidth={2.1} />
          <span>Connect</span>
        </Button>
        <Button disabled variant="primary">Disabled</Button>
        <a className={buttonClasses("secondary")} href="#buttons">
          Link
        </a>
      </div>
    </div>
  );
}

function CardSpecimen() {
  return (
    <div className="grid gap-4">
      <Card as="div" className="p-5">
        <h3 className="text-lg font-bold tracking-tight text-ink">Default Card</h3>
        <p className="mt-1 text-sm leading-6 text-inkMuted">
          20px radius, 1px line border, surface fill, card shadow.
        </p>
      </Card>
      <Card as="div" className="p-5" subtle>
        <h3 className="text-lg font-bold tracking-tight text-ink">Subtle Card</h3>
        <p className="mt-1 text-sm leading-6 text-inkMuted">
          Used for recessed metadata or secondary grouped settings.
        </p>
      </Card>
      <div className="divide-y divide-line border-y border-line">
        <div className="flex items-center justify-between py-3 text-sm">
          <span className="font-semibold text-ink">Open-canvas row</span>
          <span className="text-inkMuted">No outer card box</span>
        </div>
        <div className="flex items-center justify-between py-3 text-sm">
          <span className="font-semibold text-ink">Second row</span>
          <span className="tabular-nums text-inkMuted">11:05 AM</span>
        </div>
      </div>
    </div>
  );
}

function BadgesAndAlertsSpecimen() {
  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-2">
        <span className="text-[11px] font-bold uppercase tracking-[0.09em] text-inkMuted">
          Bare status labels (no boxes, no icons)
        </span>
        <div className="flex flex-wrap gap-x-5 gap-y-2">
          <StatusBadge label="Online" tone="ok" />
          <StatusBadge label="Needs light" tone="warn" />
          <StatusBadge label="Offline" tone="danger" />
          <StatusBadge label="Checking" tone="accent" />
          <StatusBadge label="Paused" tone="neutral" />
        </div>
      </div>

      <div className="flex flex-col gap-2">
        <span className="text-[11px] font-bold uppercase tracking-[0.09em] text-inkMuted">
          Transient confirmation (inverted toast)
        </span>
        <div>
          <InlineAlert
            action={
              <button
                className="text-xs font-semibold opacity-75 transition-opacity hover:opacity-100"
                type="button"
              >
                Undo
              </button>
            }
            tone="ok"
          >
            Home name saved
          </InlineAlert>
        </div>
      </div>

      <div className="flex flex-col gap-2.5">
        <span className="text-[11px] font-bold uppercase tracking-[0.09em] text-inkMuted">
          Persistent notices (actionable rows, no pastel wash)
        </span>
        <InlineAlert
          action={
            <button
              className="rounded-pill border border-line bg-surfaceSubtle px-3 py-1.5 text-xs font-semibold text-ink transition-colors hover:border-accent"
              type="button"
            >
              Check
            </button>
          }
          tone="warn"
        >
          Back porch is too dark to confirm a clear view.
        </InlineAlert>
        <InlineAlert
          action={
            <button
              className="rounded-pill border border-line bg-surfaceSubtle px-3 py-1.5 text-xs font-semibold text-ink transition-colors hover:border-accent"
              type="button"
            >
              Retry
            </button>
          }
          tone="danger"
        >
          Couldn&apos;t save settings. Check your connection and try again.
        </InlineAlert>
        <InlineAlert tone="accent">
          Frames are analyzed in memory unless delivered.
        </InlineAlert>
      </div>
    </div>
  );
}

function FormSpecimen({ theme }: { theme: "light" | "dark" }) {
  const emailId = `ds-email-${theme}`;
  const errorId = `ds-error-${theme}`;
  const selectId = `ds-select-${theme}`;
  const notesId = `ds-notes-${theme}`;
  const checkId = `ds-check-${theme}`;
  return (
    <div className="flex flex-col gap-4">
      <Field hint="Used for sign-in codes only." id={emailId} label="Email address" required>
        <TextInput
          aria-describedby={fieldHintId(emailId)}
          id={emailId}
          placeholder="you@example.com"
          type="email"
        />
      </Field>
      <Field error="Enter a valid home name." id={errorId} label="Home name">
        <TextInput
          aria-describedby={fieldErrorId(errorId)}
          defaultValue=""
          hasError
          id={errorId}
          placeholder="Maple Porch"
        />
      </Field>
      <Field id={selectId} label="Package wait time">
        <select className="w-full px-3.5 text-base" defaultValue="2" id={selectId}>
          <option value="1">1 hour</option>
          <option value="2">2 hours</option>
          <option value="3">3 hours</option>
        </select>
      </Field>
      <Field id={notesId} label="Disabled field">
        <TextInput disabled id={notesId} placeholder="Read-only value" />
      </Field>
      <Checkbox
        defaultChecked
        description="Minimum 48px row height with native accent-color."
        id={checkId}
        label="Front door"
      />
    </div>
  );
}

export function DesignSystemSheet() {
  return (
    <main className="page-shell py-8 sm:py-12">
      <header className="flex flex-col gap-4">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-3xl font-bold tracking-tight text-ink sm:text-4xl">
            SureSight Design System
          </h1>
          <StatusBadge label="Local dev only" tone="accent" />
        </div>
        <p className="max-w-3xl text-base leading-7 text-inkMuted">
          Living contact sheet rendered from SureSight&apos;s real UI primitives, tokens, and copy strings.
          Returns 404 whenever <code className="rounded bg-surfaceSubtle px-1.5 py-0.5 text-xs">NODE_ENV === &quot;production&quot;</code>.
        </p>
        <nav aria-label="Design system sections" className="flex flex-wrap gap-2">
          {JUMP_LINKS.map((link) => (
            <a
              className="inline-flex min-h-9 items-center rounded-pill border border-line bg-surface px-3 text-xs font-semibold text-inkMuted no-underline transition-colors hover:border-accent hover:text-ink"
              href={link.href}
              key={link.href}
            >
              {link.label}
            </a>
          ))}
        </nav>
      </header>

      <SheetSection
        description="Twilight Dusk palette tokens with RGB channel variables for Tailwind opacity modifiers and live WCAG 2.2 contrast ratios."
        id="tokens"
        title="Color Tokens"
      >
        <DualThemeRow
          render={(theme) => (
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              {COLOR_TOKEN_META.map((token) => (
                <div className="flex items-center gap-3 rounded-control border border-line bg-surface p-2.5" key={token.key}>
                  <span
                    aria-hidden="true"
                    className="h-9 w-9 shrink-0 rounded-lg border border-line"
                    style={{ backgroundColor: palette[theme][token.key] }}
                  />
                  <div className="min-w-0">
                    <div className="truncate text-xs font-bold text-ink">{token.cssVar}</div>
                    <div className="tabular-nums text-[11px] text-inkMuted">
                      {palette[theme][token.key]}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        />

        <h3 className="mt-8 text-lg font-bold text-ink">WCAG 2.2 Contrast Pairs</h3>
        <div className="mt-3 overflow-x-auto rounded-card border border-line bg-surface">
          <table className="w-full min-w-[520px] border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-line text-xs uppercase tracking-wider text-inkMuted">
                <th className="px-4 py-3 font-semibold">Pair</th>
                <th className="px-4 py-3 font-semibold">Light ratio</th>
                <th className="px-4 py-3 font-semibold">Dark ratio</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {CONTRAST_PAIRS.map((pair) => {
                const lightRatio = contrastRatio(palette.light[pair.fg], palette.light[pair.bg]);
                const darkRatio = contrastRatio(palette.dark[pair.fg], palette.dark[pair.bg]);
                return (
                  <tr key={pair.label}>
                    <td className="px-4 py-3 font-medium text-ink">{pair.label}</td>
                    <td className="px-4 py-3 tabular-nums text-inkMuted">
                      {formatContrastRatio(lightRatio)} {lightRatio >= 4.5 ? "(AA)" : "(< AA)"}
                    </td>
                    <td className="px-4 py-3 tabular-nums text-inkMuted">
                      {formatContrastRatio(darkRatio)} {darkRatio >= 4.5 ? "(AA)" : "(< AA)"}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        <h3 className="mt-8 text-lg font-bold text-ink">Woodland Scene Tokens</h3>
        <p className="mt-1 text-sm text-inkMuted">
          The live woodland backdrop renders behind this page via AppShell&apos;s AmbientBackdrop.
        </p>
        <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
          {SCENE_SWATCHES.map((swatch) => (
            <div className="rounded-control border border-line bg-surface p-3" key={swatch.cssVar}>
              <div className="flex gap-2">
                <span aria-hidden="true" className="h-6 w-6 rounded border border-line" style={{ backgroundColor: swatch.light }} />
                <span aria-hidden="true" className="h-6 w-6 rounded border border-line" style={{ backgroundColor: swatch.dark }} />
              </div>
              <div className="mt-2 text-xs font-bold text-ink">{swatch.cssVar}</div>
              <div className="mt-0.5 text-[11px] text-inkMuted">{swatch.usage}</div>
            </div>
          ))}
        </div>
      </SheetSection>

      <SheetSection
        description="Self-hosted Plus Jakarta Sans Latin variable .woff2 (400-700, display: swap). Base spacing unit is 4px; minimum touch target is 48x48px."
        id="type"
        title="Typography, Radii & Motion Math"
      >
        <div className="divide-y divide-line rounded-card border border-line bg-surface">
          {TYPE_SCALE.map((row) => (
            <div className="grid gap-1 px-5 py-4 sm:grid-cols-[180px_1fr] sm:items-baseline sm:gap-4" key={row.name}>
              <div>
                <div className="text-xs font-bold text-ink">{row.name}</div>
                <div className="text-[11px] text-inkMuted">{row.spec}</div>
              </div>
              <div className={row.className}>{row.sample}</div>
            </div>
          ))}
        </div>

        <div className="mt-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Card as="div" className="p-4">
            <div className="text-xs font-bold text-ink">Card radius</div>
            <div className="mt-1 tabular-nums text-sm text-inkMuted">{radii.card}px</div>
          </Card>
          <Card as="div" className="p-4">
            <div className="text-xs font-bold text-ink">Control radius</div>
            <div className="mt-1 tabular-nums text-sm text-inkMuted">{radii.control}px</div>
          </Card>
          <Card as="div" className="p-4">
            <div className="text-xs font-bold text-ink">Touch minimum</div>
            <div className="mt-1 tabular-nums text-sm text-inkMuted">{spacing.touchMin}px x {spacing.touchMin}px</div>
          </Card>
          <Card as="div" className="p-4">
            <div className="text-xs font-bold text-ink">Motion (tokens)</div>
            <div className="mt-1 tabular-nums text-sm text-inkMuted">
              {motion.durationMs}ms / press {motion.pressDurationMs}ms / scale {motion.pressScale}
            </div>
          </Card>
        </div>
      </SheetSection>

      <SheetSection
        description="Unified monochrome pills (42px visual, 48px touch hit area) with solid crimson danger and clean neutral disabled state."
        id="buttons"
        title="Buttons & Links"
      >
        <DualThemeRow render={() => <ButtonSpecimen />} />
      </SheetSection>

      <SheetSection
        description="Elevated cards for standalone panels and open-canvas dividers for lists."
        id="cards"
        title="Cards & Open Canvas"
      >
        <DualThemeRow render={() => <CardSpecimen />} />
      </SheetSection>

      <SheetSection
        description="Text-first status labels (no pastel bubbles or icons), inverted confirmation toasts, and neutral actionable notice rows."
        id="badges"
        title="Statuses, Toasts & Notices"
      >
        <DualThemeRow render={() => <BadgesAndAlertsSpecimen />} />
      </SheetSection>

      <SheetSection
        description="All 26 IconName glyphs (24x24 viewBox, strokeWidth 1.85, aria-hidden by default)."
        id="icons"
        title="Icons"
      >
        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 md:grid-cols-6">
          {ICON_NAMES.map((name) => (
            <div className="flex flex-col items-center gap-2 rounded-control border border-line bg-surface p-3 text-center" key={name}>
              <Icon name={name} size={20} />
              <span className="text-xs font-medium text-inkMuted">{name}</span>
            </div>
          ))}
        </div>
      </SheetSection>

      <SheetSection
        description="All 7 Pip poses rendered in both neutral (Feb-Nov) and holiday (Dec-Jan) seasons via getMascotAssetSrc(pose, resolveMascotSeason(date)). Live <Mascot /> selects the season automatically."
        id="pip"
        title="Pip Mascot Contact Sheet"
      >
        <div className="grid gap-4 md:grid-cols-2">
          {MASCOT_POSES.map((entry) => (
            <div className="rounded-card border border-line bg-surface p-4" key={entry.pose}>
              <div className="flex items-center justify-around gap-4">
                <figure className="flex flex-col items-center gap-1.5">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img
                    alt={`${entry.alt} (neutral)`}
                    className="h-24 w-24 object-contain"
                    height={96}
                    src={getMascotAssetSrc(entry.pose, NEUTRAL_SEASON)}
                    width={96}
                  />
                  <figcaption className="text-[11px] font-semibold text-inkMuted">Neutral</figcaption>
                </figure>
                <figure className="flex flex-col items-center gap-1.5">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img
                    alt={`${entry.alt} (holiday)`}
                    className="h-24 w-24 object-contain"
                    height={96}
                    src={getMascotAssetSrc(entry.pose, HOLIDAY_SEASON)}
                    width={96}
                  />
                  <figcaption className="text-[11px] font-semibold text-inkMuted">Holiday</figcaption>
                </figure>
              </div>
              <div className="mt-3 border-t border-line pt-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-bold text-ink">{entry.pose}</span>
                  <span className="tabular-nums text-xs text-inkMuted">{entry.animationClass} · {entry.duration}</span>
                </div>
                <p className="mt-1 text-xs leading-5 text-inkMuted">{entry.usage}</p>
                <p className="mt-1 text-[11px] text-inkMuted">alt: &quot;{entry.alt}&quot;</p>
              </div>
            </div>
          ))}
        </div>
      </SheetSection>

      <SheetSection
        description="New accessible Field, TextInput, and Checkbox wrappers plus native select styling."
        id="forms"
        title="Form Controls & Validation"
      >
        <DualThemeRow render={(theme) => <FormSpecimen theme={theme} />} />
      </SheetSection>

      <SheetSection
        description="Skeleton shimmer states (1.6s, hidden under reduced motion), EmptyState, and the live page ThemeToggle."
        id="states"
        title="Loading, Empty & ThemeToggle"
      >
        <div className="grid gap-4 lg:grid-cols-2">
          <Card as="div" className="flex flex-col gap-4 p-5">
            <h3 className="text-lg font-bold text-ink">Skeleton Loading</h3>
            <div aria-busy="true" className="flex flex-col gap-3">
              <Skeleton className="h-6 w-40" />
              <Skeleton className="h-4 w-full" />
              <Skeleton className="h-4 w-5/6" />
              <Skeleton className="h-24 w-full rounded-card" />
            </div>
          </Card>
          <Card as="div" className="p-5">
            <EmptyState
              action={<Button variant="secondary">{strings.refresh}</Button>}
              description="No camera checks have been recorded yet."
              pose="clear"
              title="All quiet for now"
            />
          </Card>
        </div>
        <Card as="div" className="mt-4 p-5">
          <h3 className="text-lg font-bold text-ink">{strings.appearanceTitle}</h3>
          <p className="mt-1 text-sm text-inkMuted">{strings.appearanceDescription}</p>
          <div className="mt-4 max-w-md">
            <ThemeToggle />
          </div>
        </Card>
      </SheetSection>

      <SheetSection
        description="Exported directly from AppShell.tsx so this sheet mirrors real navigation metadata."
        id="navigation"
        title="Navigation & Brand Lockup"
      >
        <div className="grid gap-4 md:grid-cols-3">
          <Card as="div" className="p-5">
            <div className="text-xs font-bold uppercase tracking-wider text-inkMuted">BrandLockup</div>
            <div className="mt-3">
              <BrandLockup />
            </div>
          </Card>
          <Card as="div" className="p-5">
            <div className="text-xs font-bold uppercase tracking-wider text-inkMuted">
              DESKTOP_NAV ({DESKTOP_NAV.length})
            </div>
            <ul className="mt-3 flex flex-col gap-1.5 text-sm">
              {DESKTOP_NAV.map((item) => (
                <li className="flex items-center gap-2 text-ink" key={item.href}>
                  <Icon name={item.icon} size={16} />
                  <span className="font-semibold">{item.label}</span>
                  <span className="text-xs text-inkMuted">{item.href}</span>
                </li>
              ))}
            </ul>
          </Card>
          <Card as="div" className="p-5">
            <div className="text-xs font-bold uppercase tracking-wider text-inkMuted">
              MOBILE_TABS ({MOBILE_TABS.length})
            </div>
            <ul className="mt-3 flex flex-col gap-1.5 text-sm">
              {MOBILE_TABS.map((item) => (
                <li className="flex items-center gap-2 text-ink" key={item.href}>
                  <Icon name={item.icon} size={16} />
                  <span className="font-semibold">{item.label}</span>
                  <span className="text-xs text-inkMuted">{item.href}</span>
                </li>
              ))}
            </ul>
          </Card>
        </div>
      </SheetSection>

      <SheetSection
        description="Public acquisition SEO lives on suresight.app; app.suresight.app stays noindex, nofollow."
        id="seo"
        title="SEO & Route Matrix"
      >
        <div className="mb-6 overflow-x-auto rounded-card border border-line bg-surface">
          <table className="w-full min-w-[600px] border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-line text-xs uppercase tracking-wider text-inkMuted">
                <th className="px-4 py-3 font-semibold">Requirement</th>
                <th className="px-4 py-3 font-semibold">Target</th>
                <th className="px-4 py-3 font-semibold">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {SEO_PLAYBOOK.map((entry) => (
                <tr key={entry.item}>
                  <td className="px-4 py-3 font-semibold text-ink">{entry.item}</td>
                  <td className="px-4 py-3 text-xs leading-5 text-inkMuted">{entry.target}</td>
                  <td className="px-4 py-3">
                    <StatusBadge
                      label={entry.status}
                      tone={entry.status === "Done" ? "ok" : entry.status === "Partial" ? "warn" : "danger"}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="overflow-x-auto rounded-card border border-line bg-surface">
          <table className="w-full min-w-[680px] border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-line text-xs uppercase tracking-wider text-inkMuted">
                <th className="px-4 py-3 font-semibold">Surface</th>
                <th className="px-4 py-3 font-semibold">Route</th>
                <th className="px-4 py-3 font-semibold">Nav chrome</th>
                <th className="px-4 py-3 font-semibold">Current robots</th>
                <th className="px-4 py-3 font-semibold">Target robots</th>
                <th className="px-4 py-3 font-semibold">Description</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {ROUTE_SEO_MATRIX.map((row) => (
                <tr key={`${row.surface}-${row.route}`}>
                  <td className="px-4 py-3">
                    <StatusBadge
                      label={row.surface}
                      tone={row.surface === "landing" ? "ok" : "neutral"}
                    />
                  </td>
                  <td className="px-4 py-3 font-mono text-xs text-ink">{row.route}</td>
                  <td className="px-4 py-3 text-xs text-inkMuted">{row.navChrome}</td>
                  <td className="px-4 py-3 text-xs text-inkMuted">{row.currentRobots}</td>
                  <td className="px-4 py-3 text-xs font-semibold text-ink">{row.targetRobots}</td>
                  <td className="px-4 py-3 text-xs text-inkMuted">{row.descriptionStatus}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </SheetSection>

      <SheetSection
        description="Verified discrepancies between code, tokens, landing CSS, and target SEO/copy rules. Documented here without silently changing product screens."
        id="drift"
        title="Verified Drift Inventory"
      >
        <ul className="divide-y divide-line rounded-card border border-line bg-surface">
          {DRIFT_ITEMS.map((item) => (
            <li className="flex flex-col gap-1 px-5 py-4 sm:flex-row sm:items-start sm:justify-between sm:gap-4" key={item.title}>
              <div className="min-w-0">
                <div className="text-sm font-bold text-ink">{item.title}</div>
                <p className="mt-0.5 text-sm leading-6 text-inkMuted">{item.detail}</p>
              </div>
              <StatusBadge className="shrink-0 self-start" label={item.area} tone="warn" />
            </li>
          ))}
        </ul>
      </SheetSection>
    </main>
  );
}
