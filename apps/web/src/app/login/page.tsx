import { LoginView } from "@/components/LoginView";
import { strings } from "@/strings";

export default function LoginPage() {
  return <main className="page-shell py-8 sm:py-12"><p className="text-sm font-bold uppercase tracking-[0.14em] text-accent">{strings.brand}</p><LoginView /></main>;
}
