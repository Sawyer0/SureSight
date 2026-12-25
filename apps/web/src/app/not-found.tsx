import Link from "next/link";
import { Card } from "@/components/ui/Card";
import { Mascot } from "@/components/ui/Mascot";
import { Icon } from "@/components/ui/Icon";
import { buttonClasses } from "@/components/ui/Button";
import { strings } from "@/strings";

export default function NotFound() {
  return (
    <main className="page-shell py-10 sm:py-16">
      <Card className="mx-auto flex max-w-md flex-col items-center p-6 text-center sm:p-8">
        <Mascot pose="lost" size={140} />
        <p className="mt-3 tabular-nums text-xs font-bold uppercase tracking-[0.18em] text-accent">
          404
        </p>
        <h1 className="mt-1.5 text-2xl font-bold tracking-tight text-ink">
          {strings.notFoundTitle}
        </h1>
        <p className="mt-2 max-w-sm text-sm leading-6 text-inkMuted">
          {strings.notFoundDescription}
        </p>
        <Link className={buttonClasses("primary", "mt-6 w-full sm:w-auto")} href="/">
          <Icon name="home" size={18} />
          <span>{strings.notFoundAction}</span>
        </Link>
      </Card>
    </main>
  );
}
