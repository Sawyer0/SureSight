import { LiveCameraView } from "@/components/LiveCameraView";
import { strings } from "@/strings";

type LivePageProps = {
  params: Promise<{ link_token: string }>;
  searchParams: Promise<{ snapshot?: string }>;
};

export default async function LivePage({ params, searchParams }: LivePageProps) {
  const [{ link_token: ticket }, query] = await Promise.all([params, searchParams]);
  return <main className="page-shell py-10 sm:py-16">
    <section aria-labelledby="live-title" className="card mx-auto max-w-3xl p-6 sm:p-10">
      <h1 className="text-3xl font-bold" id="live-title">{strings.liveTitle}</h1>
      <LiveCameraView ticket={ticket} {...(query.snapshot === undefined ? {} : { snapshotUrl: query.snapshot })} />
    </section>
  </main>;
}
