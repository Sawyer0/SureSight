import { ConfirmationView } from "@/components/ConfirmationView";
import { Card } from "@/components/ui/Card";
import { strings } from "@/strings";

type ConfirmationPageProps = { params: Promise<{ id: string }> };

export default async function ConfirmationPage({ params }: ConfirmationPageProps) {
  const { id } = await params;
  return (
    <main className="page-shell py-8 sm:py-14">
      <Card aria-labelledby="confirm-title" className="mx-auto max-w-2xl p-6 sm:p-8">
        <h1 className="text-2xl font-bold tracking-tight text-ink sm:text-3xl" id="confirm-title">
          {strings.confirmTitle}
        </h1>
        <ConfirmationView id={id} />
      </Card>
    </main>
  );
}
