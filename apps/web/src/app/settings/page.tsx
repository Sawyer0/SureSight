import { SettingsView } from "@/components/SettingsView";
import { strings } from "@/strings";

export default function SettingsPage() {
  return (
    <main className="page-shell py-6 sm:py-10">
      <h1 className="text-2xl font-bold tracking-tight text-ink sm:text-4xl">
        {strings.settingsTitle}
      </h1>
      <SettingsView />
    </main>
  );
}
