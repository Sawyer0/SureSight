import { ConfirmationView } from "@/components/ConfirmationView";
import { strings } from "@/strings";

type ConfirmationPageProps = { params: Promise<{ id: string }> };

export default async function ConfirmationPage({ params }: ConfirmationPageProps) {
  const { id } = await params;
  return <main className="page-shell py-10 sm:py-16"><section aria-labelledby="confirm-title" className="card mx-auto max-w-2xl p-6 sm:p-10">
    <p className="text-sm font-bold uppercase tracking-[0.14em] text-accent">{strings.brand}</p>
    <h1 className="mt-3 text-3xl font-bold" id="confirm-title">{strings.confirmTitle}</h1>
    <ConfirmationView id={id} />
  </section></main>;
}
