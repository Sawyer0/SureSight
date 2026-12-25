import Link from "next/link";
import { Mascot } from "@/components/ui/Mascot";
import { Icon } from "@/components/ui/Icon";
import { buttonClasses } from "@/components/ui/Button";
import { strings } from "@/strings";

export default function NotFound() {
  return (
    <main className="page-shell py-12 sm:py-20">
      <div className="mx-auto flex max-w-md flex-col items-center text-center">
        <div className="flex h-44 w-44 items-center justify-center rounded-pill bg-accentSoft">
          <Mascot pose="lost" size={148} />
        </div>
        <p className="mt-5 tabular-nums text-xs font-bold uppercase tracking-[0.18em] text-accent">
          404
        </p>
        <h1 className="mt-1.5 text-3xl font-bold tracking-tight text-ink">
          {strings.notFoundTitle}
        </h1>
        <p className="mt-2 max-w-sm text-sm leading-6 text-inkMuted">
          {strings.notFoundDescription}
        </p>
        <Link className={buttonClasses("primary", "mt-6 w-full rounded-pill px-7 sm:w-auto")} href="/">
          <Icon name="home" size={18} />
          <span>{strings.notFoundAction}</span>
        </Link>
      </div>
    </main>
  );
}
