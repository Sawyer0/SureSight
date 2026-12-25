"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { SessionActions } from "@/components/SessionActions";
import { Icon, type IconName } from "@/components/ui/Icon";
import { strings } from "@/strings";

type NavItem = Readonly<{
  href: string;
  label: string;
  mobileLabel: string;
  icon: IconName;
}>;

const DESKTOP_NAV: ReadonlyArray<NavItem> = [
  { href: "/", label: strings.homeLink, mobileLabel: strings.homeLink, icon: "home" },
  { href: "/link", label: strings.connectRing, mobileLabel: strings.linkTabLabel, icon: "link" },
  { href: "/setup", label: strings.setupLink, mobileLabel: strings.setupTabLabel, icon: "setup" },
  { href: "/activity", label: strings.activityLink, mobileLabel: strings.activityTabLabel, icon: "activity" },
  { href: "/settings", label: strings.settingsLink, mobileLabel: strings.settingsTabLabel, icon: "settings" },
];

const MOBILE_TABS: ReadonlyArray<NavItem> = [
  { href: "/", label: strings.homeLink, mobileLabel: strings.homeLink, icon: "home" },
  { href: "/activity", label: strings.activityLink, mobileLabel: strings.activityTabLabel, icon: "activity" },
  { href: "/setup", label: strings.setupLink, mobileLabel: strings.setupTabLabel, icon: "setup" },
  { href: "/settings", label: strings.settingsLink, mobileLabel: strings.settingsTabLabel, icon: "settings" },
];

function isRouteActive(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}

function hidesBottomTabs(pathname: string): boolean {
  return pathname === "/login" || pathname.startsWith("/confirm/");
}

function BrandLockup() {
  return (
    <Link
      className="inline-flex min-h-touch items-center gap-2.5 text-lg font-bold tracking-tight text-ink no-underline"
      href="/"
    >
      <span
        aria-hidden="true"
        className="inline-block h-9 w-9 shrink-0 overflow-hidden rounded-control border border-line bg-[#FAF8F5] shadow-sm"
      >
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          alt=""
          className="block h-[142%] w-[142%] max-w-none translate-y-[8%] object-cover object-[50%_24%]"
          height={36}
          src="/icons/icon-192.png"
          width={36}
        />
      </span>
      <span>
        Sure<span className="text-accent">Sight</span>
      </span>
    </Link>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname() ?? "/";
  const showMobileTabs = !hidesBottomTabs(pathname);
  const showDesktopRail = !hidesBottomTabs(pathname);

  return (
    <div className="min-h-dvh bg-bg text-ink md:flex">
      <a
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-control focus:bg-accent focus:px-4 focus:py-3 focus:font-semibold focus:text-accentInk"
        href="#main-content"
      >
        {strings.skipToContent}
      </a>

      {/* Desktop: seamless open-canvas left rail (no bg box, no border line) */}
      {showDesktopRail && (
        <aside className="sticky top-0 hidden h-dvh w-60 shrink-0 flex-col px-5 pb-6 pt-7 md:flex">
          <div className="px-2">
            <BrandLockup />
          </div>

          <nav aria-label={strings.mainNavLabel} className="mt-8 flex flex-col gap-1">
            {DESKTOP_NAV.map((item) => {
              const active = isRouteActive(pathname, item.href);
              return (
                <Link
                  key={item.href}
                  aria-current={active ? "page" : undefined}
                  className={`inline-flex min-h-touch items-center gap-3 rounded-pill px-3.5 text-sm font-semibold no-underline transition-colors pressable ${
                    active
                      ? "bg-accentSoft text-accent"
                      : "text-inkMuted hover:bg-surfaceSubtle hover:text-ink"
                  }`}
                  href={item.href}
                >
                  <Icon name={item.icon} size={18} />
                  <span>{item.label}</span>
                </Link>
              );
            })}
          </nav>

          <div className="mt-auto px-1 pt-6">
            <SessionActions />
          </div>
        </aside>
      )}

      <div className="min-w-0 flex-1">
        {/* Mobile (and focus screens without rail): non-sticky centered brand mark */}
        <header
          className={`flex items-center justify-center px-4 pt-5 pb-1 ${
            showDesktopRail ? "md:hidden" : "md:pt-8"
          }`}
        >
          <BrandLockup />
        </header>

        <div className={showMobileTabs ? "safe-main-pad" : "pb-10"} id="main-content">
          {children}
        </div>
      </div>

      {/* Mobile: floating bottom pill dock */}
      {showMobileTabs && (
        <nav
          aria-label={strings.mainNavLabel}
          className="safe-floating-dock fixed inset-x-4 z-30 mx-auto max-w-md rounded-pill border border-line bg-surface/90 p-1.5 shadow-nav backdrop-blur-md md:hidden"
        >
          <ul className="grid grid-cols-4 gap-1">
            {MOBILE_TABS.map((item) => {
              const active = isRouteActive(pathname, item.href);
              return (
                <li key={item.href}>
                  <Link
                    aria-current={active ? "page" : undefined}
                    className={`flex min-h-touch flex-col items-center justify-center gap-0.5 rounded-pill px-2 py-1.5 text-[11px] font-semibold no-underline transition-colors pressable ${
                      active
                        ? "bg-accentSoft text-accent"
                        : "text-inkMuted hover:text-ink"
                    }`}
                    href={item.href}
                  >
                    <Icon name={item.icon} size={19} />
                    <span>{item.mobileLabel}</span>
                  </Link>
                </li>
              );
            })}
          </ul>
        </nav>
      )}
    </div>
  );
}
