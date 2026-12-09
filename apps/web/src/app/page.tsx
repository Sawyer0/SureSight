import { HomeView } from "@/components/HomeView";
import { strings } from "@/strings";

export default function HomePage() {
  return <main className="page-shell py-10 sm:py-16">
    <p className="mb-3 text-sm font-bold uppercase tracking-[0.14em] text-accent">{strings.brand}</p>
    <h1 className="max-w-2xl text-3xl font-bold leading-tight sm:text-5xl">{strings.homeTitle}</h1>
    <p className="mt-4 max-w-xl text-lg leading-7 text-slate-600">{strings.greeting}</p>
    <HomeView />
  </main>;
}
