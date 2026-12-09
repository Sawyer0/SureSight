import { strings } from "@/strings";

export default function LinkPage() {
  return <main className="page-shell py-10 sm:py-16"><section aria-labelledby="link-title" className="card mx-auto max-w-2xl p-6 sm:p-10">
    <p className="text-sm font-bold uppercase tracking-[0.14em] text-accent">{strings.brand}</p>
    <h1 className="mt-3 text-3xl font-bold" id="link-title">{strings.linkTitle}</h1>
    <p className="mt-4 text-base leading-7 text-slate-600">{strings.linkDescription}</p>
    <a className="button button-primary mt-7 w-full sm:w-auto" href={strings.linkStartUrl} rel="noreferrer" target="_blank">{strings.linkStart}</a>
    <p className="mt-5 rounded-xl bg-accentSoft p-4 text-sm leading-6 text-ink" role="status">{strings.linkNotice}</p>
  </section></main>;
}
