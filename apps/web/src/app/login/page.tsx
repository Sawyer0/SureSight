import { LoginView } from "@/components/LoginView";
import { strings } from "@/strings";
import { Suspense } from "react";

export default function LoginPage() {
  return <main className="page-shell py-8 sm:py-12"><p className="text-sm font-bold uppercase tracking-[0.14em] text-accent">{strings.brand}</p><Suspense fallback={<section className="card mx-auto mt-10 max-w-lg p-6 sm:p-8" />}><LoginView /></Suspense></main>;
}
