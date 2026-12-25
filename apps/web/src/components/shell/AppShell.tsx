"use client";

import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { SessionActions } from "@/components/SessionActions";
import { Icon, type IconName } from "@/components/ui/Icon";
import { strings } from "@/strings";

const SIDEBAR_STORAGE_KEY = "suresight:sidebar-collapsed";

type NavItem = Readonly<{
  href: string;
  label: string;
  icon: IconName;
}>;

const DESKTOP_NAV: ReadonlyArray<NavItem> = [
  { href: "/", label: strings.homeLink, icon: "home" },
  { href: "/link", label: strings.linkTabLabel, icon: "link" },
  { href: "/activity", label: strings.activityTabLabel, icon: "activity" },
  { href: "/setup", label: strings.setupTabLabel, icon: "setup" },
  { href: "/settings", label: strings.settingsTabLabel, icon: "settings" },
];

const MOBILE_TABS: ReadonlyArray<NavItem> = [
  { href: "/", label: strings.homeLink, icon: "home" },
  { href: "/activity", label: strings.activityTabLabel, icon: "activity" },
  { href: "/setup", label: strings.setupTabLabel, icon: "setup" },
  { href: "/settings", label: strings.settingsTabLabel, icon: "settings" },
];

function isRouteActive(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}

function hidesBottomTabs(pathname: string): boolean {
  return pathname === "/login" || pathname.startsWith("/confirm/");
}

function BrandLockup({ compact = false }: { compact?: boolean }) {
  return (
    <Link
      aria-label={compact ? strings.brand : undefined}
      className="inline-flex min-h-touch items-center gap-2.5 text-lg font-bold tracking-tight text-ink no-underline"
      href="/"
      title={compact ? strings.brand : undefined}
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
      {!compact && (
        <span>
          Sure<span className="text-accent">Sight</span>
        </span>
      )}
    </Link>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname() ?? "/";
  const showMobileTabs = !hidesBottomTabs(pathname);
  const showDesktopRail = !hidesBottomTabs(pathname);
  const [collapsed, setCollapsed] = useState(false);

  useEffect(() => {
    try {
      if (window.localStorage.getItem(SIDEBAR_STORAGE_KEY) === "true") {
        setCollapsed(true);
      }
    } catch {
      // Ignore storage access failures in restricted browsers.
    }
  }, []);

  function toggleSidebar() {
    setCollapsed((current) => {
      const next = !current;
      try {
        window.localStorage.setItem(SIDEBAR_STORAGE_KEY, String(next));
      } catch {
        // Ignore storage access failures in restricted browsers.
      }
      return next;
    });
  }

  return (
    <div className="min-h-dvh bg-bg text-ink md:flex">
      <a
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-control focus:bg-accent focus:px-4 focus:py-3 focus:font-semibold focus:text-accentInk"
        href="#main-content"
      >
        {strings.skipToContent}
      </a>

      {/* Desktop: seamless collapsible open-canvas left rail */}
      {showDesktopRail && (
        <aside
          className={`sticky top-0 hidden h-dvh shrink-0 flex-col pb-6 pt-7 motion-safe:transition-[width] motion-safe:duration-150 md:flex ${
            collapsed ? "w-20 items-center px-3" : "w-56 px-5"
          }`}
        >
          <div className={collapsed ? "flex justify-center" : "px-2"}>
            <BrandLockup compact={collapsed} />
          </div>

          <nav
            aria-label={strings.mainNavLabel}
            className="flex flex-1 flex-col justify-evenly py-8"
          >
            {DESKTOP_NAV.map((item) => {
              const active = isRouteActive(pathname, item.href);
              return (
                <Link
                  key={item.href}
                  aria-current={active ? "page" : undefined}
                  aria-label={collapsed ? item.label : undefined}
                  className={`inline-flex min-h-touch items-center gap-3 rounded-pill text-sm font-semibold no-underline transition-colors pressable ${
                    collapsed ? "w-11 justify-center px-0" : "px-3.5"
                  } ${
                    active
                      ? "bg-accentSoft text-accent"
                      : "text-inkMuted hover:bg-surfaceSubtle hover:text-ink"
                  }`}
                  href={item.href}
                  title={collapsed ? item.label : undefined}
                >
                  <Icon name={item.icon} size={19} />
                  {!collapsed && <span>{item.label}</span>}
                </Link>
              );
            })}
          </nav>

          <div className={`flex flex-col gap-2 pt-2 ${collapsed ? "items-center" : "items-start"}`}>
            <SessionActions compact={collapsed} />
            <button
              aria-expanded={!collapsed}
              aria-label={collapsed ? strings.expandSidebar : strings.collapseSidebar}
              className={`inline-flex min-h-touch items-center gap-2 rounded-pill text-sm font-semibold text-inkMuted transition-colors hover:bg-surfaceSubtle hover:text-ink pressable ${
                collapsed ? "w-11 justify-center px-0" : "px-3.5"
              }`}
              onClick={toggleSidebar}
              title={collapsed ? strings.expandSidebar : strings.collapseSidebar}
              type="button"
            >
              <Icon
                className={collapsed ? "" : "rotate-180"}
                name="chevronRight"
                size={18}
              />
              {!collapsed && <span>{strings.collapseSidebar}</span>}
            </button>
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
                    <span>{item.label}</span>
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
