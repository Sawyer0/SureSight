import type { Metadata } from "next";
import type { ReactNode } from "react";
import Link from "next/link";
import "./globals.css";
import { strings } from "@/strings";
import { SessionActions } from "@/components/SessionActions";

export const metadata: Metadata = { title: strings.brand, description: "Check-ins and shared peace of mind for your home." };
type RootLayoutProps = Readonly<{ children: ReactNode }>;

export default function RootLayout({ children }: RootLayoutProps) {
  return <html lang="en"><body>
    <header className="border-b border-line bg-white"><div className="page-shell flex min-h-16 items-center justify-between">
      <Link className="text-lg font-bold text-ink no-underline" href="/">{strings.brand}</Link>
      <nav aria-label="Main navigation" className="flex flex-wrap items-center gap-3 text-sm font-semibold sm:gap-5">
        <Link className="text-accent underline-offset-4 hover:underline" href="/">Home</Link>
        <Link className="text-accent underline-offset-4 hover:underline" href="/link">{strings.connectRing}</Link>
        <Link className="text-accent underline-offset-4 hover:underline" href="/setup">{strings.setupLink}</Link>
        <Link className="text-accent underline-offset-4 hover:underline" href="/activity">{strings.activityLink}</Link>
        <Link className="text-accent underline-offset-4 hover:underline" href="/settings">{strings.settingsLink}</Link>
        <SessionActions />
      </nav>
    </div></header>{children}
  </body></html>;
}
