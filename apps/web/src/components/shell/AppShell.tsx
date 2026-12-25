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

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname() ?? "/";
  const showMobileTabs = !hidesBottomTabs(pathname);

  return (
    <div className="min-h-dvh bg-bg text-ink">
      <a
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-control focus:bg-accent focus:px-4 focus:py-3 focus:font-semibold focus:text-accentInk"
        href="#main-content"
      >
        {strings.skipToContent}
      </a>

      <header className="sticky top-0 z-30 border-b border-line bg-surface/95 backdrop-blur-sm">
        <div className="page-shell flex min-h-16 items-center justify-between gap-4">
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

          <nav
            aria-label={strings.mainNavLabel}
            className="hidden items-center gap-1 md:flex"
          >
            {DESKTOP_NAV.map((item) => {
              const active = isRouteActive(pathname, item.href);
              return (
                <Link
                  key={item.href}
                  aria-current={active ? "page" : undefined}
                  className={`inline-flex min-h-touch items-center gap-2 rounded-control px-3 text-sm font-semibold no-underline transition-colors pressable ${
                    active
                      ? "bg-accentSoft text-accent"
                      : "text-inkMuted hover:bg-surfaceSubtle hover:text-ink"
                  }`}
                  href={item.href}
                >
                  <span>{item.label}</span>
                </Link>
              );
            })}
          </nav>

          <div className="flex shrink-0 items-center">
            <SessionActions />
          </div>
        </div>
      </header>

      <div className={showMobileTabs ? "safe-main-pad" : "pb-10"} id="main-content">
        {children}
      </div>

      {showMobileTabs && (
        <nav
          aria-label={strings.mainNavLabel}
          className="safe-bottom-nav fixed inset-x-0 bottom-0 z-30 border-t border-line bg-surface shadow-nav md:hidden"
        >
          <ul className="mx-auto grid max-w-lg grid-cols-4 gap-1 px-1 pt-1">
            {MOBILE_TABS.map((item) => {
              const active = isRouteActive(pathname, item.href);
              return (
                <li key={item.href}>
                  <Link
                    aria-current={active ? "page" : undefined}
                    className={`relative flex min-h-touch flex-col items-center justify-center gap-0.5 rounded-control px-2 py-1.5 text-xs font-semibold no-underline transition-colors ${
                      active
                        ? "text-accent"
                        : "text-inkMuted hover:bg-surfaceSubtle hover:text-ink"
                    }`}
                    href={item.href}
                  >
                    {active && (
                      <span
                        aria-hidden="true"
                        className="absolute inset-x-3 top-0 h-0.5 rounded-pill bg-accent"
                      />
                    )}
                    <Icon name={item.icon} size={20} />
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
