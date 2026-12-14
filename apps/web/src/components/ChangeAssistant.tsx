"use client";

import { useState, type FormEvent } from "react";
import { api, type AgentCard } from "@/lib/api";
import { strings } from "@/strings";

type ChangeAssistantProps = { homeId: string };

export function ChangeAssistant({ homeId }: ChangeAssistantProps) {
  const [message, setMessage] = useState("");
  const [threadId, setThreadId] = useState<string | null>(null);
  const [card, setCard] = useState<AgentCard | null>(null);
  const [confirmationUrl, setConfirmationUrl] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  async function requestChange(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    const request = message.trim();
    if (request === "" || busy) return;
    setBusy(true);
    setFailed(false);
    setCard(null);
    setConfirmationUrl(null);
    try {
      const nextThreadId = await api.streamChat(
        homeId,
        request,
        threadId,
        setCard,
        ({ url }) => {
          const parsed = new URL(url);
          if (parsed.origin !== window.location.origin) {
            throw new Error("Change confirmation link does not belong to SureSight");
          }
          setConfirmationUrl(parsed.href);
        },
      );
      setThreadId(nextThreadId);
      setMessage("");
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  return <section className="card p-6 sm:col-span-2" aria-labelledby="change-assistant-title">
    <h2 id="change-assistant-title" className="text-xl font-bold">{strings.changeAssistantTitle}</h2>
    <p className="mt-2 text-slate-600">{strings.changeAssistantDescription}</p>
    <form className="mt-4 grid gap-3" onSubmit={(event) => { void requestChange(event); }}>
      <label className="grid gap-2 font-semibold" htmlFor="change-request">
        {strings.changeAssistantInput}
        <textarea id="change-request" className="min-h-24 rounded-xl border border-slate-300 p-3 font-normal"
          maxLength={8000} required value={message} onChange={(event) => setMessage(event.target.value)} />
      </label>
      <button className="button button-primary justify-self-start" disabled={busy || message.trim() === ""} type="submit">
        {busy ? strings.changeAssistantWorking : strings.changeAssistantSend}
      </button>
    </form>
    {busy && <p className="mt-3" role="status" aria-live="polite">{strings.changeAssistantWorking}</p>}
    {failed && <p className="mt-3 text-warning" role="status" aria-live="assertive">{strings.changeAssistantError}</p>}
    {card !== null && <article className="mt-4 rounded-xl bg-paper p-4" aria-live="polite">
      <p>{card.message}</p>
      <p className="mt-2 text-sm text-slate-600">{card.status.replaceAll("_", " ")}</p>
      {card.media_url !== null && <a className="mt-2 inline-block underline" href={card.media_url}>{strings.liveSnapshotAlt}</a>}
    </article>}
    {confirmationUrl !== null && <a className="button button-secondary mt-4" href={confirmationUrl}>
      {strings.changeAssistantLink}
    </a>}
  </section>;
}
