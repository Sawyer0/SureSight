"use client";

import { useState, type FormEvent } from "react";
import { api, type AgentCard } from "@/lib/api";
import { Card } from "@/components/ui/Card";
import { Button, buttonClasses } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { InlineAlert } from "@/components/ui/InlineAlert";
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

  return (
    <Card
      aria-labelledby="change-assistant-title"
      className="p-5 sm:col-span-2"
      subtle
    >
      <div className="flex items-center gap-2.5">
        <Icon className="text-accent" name="sparkles" size={20} />
        <h2 className="text-lg font-bold text-ink" id="change-assistant-title">
          {strings.changeAssistantTitle}
        </h2>
      </div>
      <p className="mt-2 text-sm leading-6 text-inkMuted">{strings.changeAssistantDescription}</p>
      <form
        className="mt-4 grid gap-3"
        onSubmit={(event) => {
          void requestChange(event);
        }}
      >
        <label className="grid gap-2 text-sm font-semibold text-ink" htmlFor="change-request">
          {strings.changeAssistantInput}
          <textarea
            className="min-h-24 p-3.5 text-base font-normal"
            id="change-request"
            maxLength={8000}
            onChange={(event) => setMessage(event.target.value)}
            required
            value={message}
          />
        </label>
        <Button
          className="justify-self-start"
          disabled={busy || message.trim() === ""}
          type="submit"
          variant="primary"
        >
          {busy ? strings.changeAssistantWorking : strings.changeAssistantSend}
        </Button>
      </form>
      {busy && (
        <p aria-live="polite" className="mt-3 text-sm text-inkMuted" role="status">
          {strings.changeAssistantWorking}
        </p>
      )}
      {failed && (
        <InlineAlert className="mt-3" live="assertive" role="status" tone="warn">
          {strings.changeAssistantError}
        </InlineAlert>
      )}
      {card !== null && (
        <article
          aria-live="polite"
          className="mt-4 rounded-control border border-line bg-surface p-4"
        >
          <p className="text-ink">{card.message}</p>
          <p className="mt-2 text-sm text-inkMuted">{card.status.replaceAll("_", " ")}</p>
          {card.media_url !== null && (
            <a
              className="mt-2 inline-block text-sm font-semibold text-accent underline underline-offset-4"
              href={card.media_url}
            >
              {strings.liveSnapshotAlt}
            </a>
          )}
        </article>
      )}
      {confirmationUrl !== null && (
        <a className={buttonClasses("secondary", "mt-4")} href={confirmationUrl}>
          {strings.changeAssistantLink}
        </a>
      )}
    </Card>
  );
}
