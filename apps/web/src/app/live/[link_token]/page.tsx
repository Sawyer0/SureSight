import { LiveCameraView } from "@/components/LiveCameraView";
import { strings } from "@/strings";

type LivePageProps = {
  params: Promise<{ link_token: string }>;
};

export default async function LivePage({ params }: LivePageProps) {
  const { link_token: ticket } = await params;
  return <main className="page-shell py-10 sm:py-16">
    <section aria-labelledby="live-title" className="card mx-auto max-w-3xl p-6 sm:p-10">
      <h1 className="text-3xl font-bold" id="live-title">{strings.liveTitle}</h1>
      <LiveCameraView ticket={ticket} />
    </section>
  </main>;
}
