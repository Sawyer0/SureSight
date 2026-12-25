import { ConfirmationView } from "@/components/ConfirmationView";
import { strings } from "@/strings";

type ConfirmationPageProps = { params: Promise<{ id: string }> };

export default async function ConfirmationPage({ params }: ConfirmationPageProps) {
  const { id } = await params;
  return (
    <main className="page-shell py-8 sm:py-14">
      <section aria-labelledby="confirm-title" className="mx-auto max-w-xl">
        <h1 className="text-2xl font-bold tracking-tight text-ink sm:text-3xl" id="confirm-title">
          {strings.confirmTitle}
        </h1>
        <ConfirmationView id={id} />
      </section>
    </main>
  );
}
