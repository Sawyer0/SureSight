import { SetupView } from "@/components/SetupView";
import { strings } from "@/strings";

export default function SetupPage() {
  return (
    <main className="page-shell py-6 sm:py-10">
      <h1 className="text-2xl font-bold tracking-tight text-ink sm:text-4xl">
        {strings.setupTitle}
      </h1>
      <SetupView />
    </main>
  );
}
