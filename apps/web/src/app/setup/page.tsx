import { SetupView } from "@/components/SetupView";
import { strings } from "@/strings";

export default function SetupPage() {
  return <main className="page-shell py-8 sm:py-12">
    <p className="text-sm font-bold uppercase tracking-[0.14em] text-accent">{strings.brand}</p>
    <h1 className="mt-3 text-3xl font-bold">{strings.setupTitle}</h1>
    <SetupView />
  </main>;
}
