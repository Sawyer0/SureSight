import { HomeView } from "@/components/HomeView";
import { strings } from "@/strings";

export default function HomePage() {
  return (
    <main className="page-shell py-6 sm:py-10">
      <div className="max-w-2xl">
        <h1 className="text-2xl font-bold tracking-tight text-ink sm:text-4xl">
          {strings.homeTitle}
        </h1>
        <p className="mt-2 text-base leading-6 text-inkMuted">{strings.greeting}</p>
      </div>
      <HomeView />
    </main>
  );
}
