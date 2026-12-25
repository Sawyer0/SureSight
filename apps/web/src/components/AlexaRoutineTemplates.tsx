"use client";

import { useState } from "react";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { strings } from "@/strings";

/** Acceptance reference: camera-status-dashboard / V1 includes routine guidance and settings. */
export function AlexaRoutineTemplates() {
  const [copiedPhrase, setCopiedPhrase] = useState<string | null>(null);

  const templates = [
    { title: strings.routineCameraOverview, action: strings.setupAlexaPhraseCameras },
    { title: strings.routineCameraAttention, action: strings.setupAlexaPhraseAttention },
    { title: strings.routinePackageWaiting, action: strings.setupAlexaPhrasePackage },
  ];

  async function copyPhrase(phrase: string): Promise<void> {
    if (typeof navigator !== "undefined" && navigator.clipboard !== undefined) {
      try {
        await navigator.clipboard.writeText(phrase);
        setCopiedPhrase(phrase);
        window.setTimeout(() => {
          setCopiedPhrase((current) => (current === phrase ? null : current));
        }, 2000);
      } catch {
        // Ignore clipboard errors in restricted browsers; text remains selectable.
      }
    }
  }

  return (
    <section aria-labelledby="routine-templates-heading">
      <h2 className="text-xl font-bold tracking-tight text-ink" id="routine-templates-heading">
        {strings.setupAlexaTitle}
      </h2>
      <p className="mt-2 text-sm leading-6 text-inkMuted">{strings.routineTemplatesDescription}</p>
      <ul className="mt-4 divide-y divide-line border-t border-line">
        {templates.map((template) => {
          const isCopied = copiedPhrase === template.action;
          return (
            <li
              key={template.title}
              className="flex flex-wrap items-center justify-between gap-3 py-4"
            >
              <div className="min-w-0 flex-1">
                <h3 className="font-semibold text-ink">{template.title}</h3>
                <p className="mt-1 select-text text-sm text-inkMuted">
                  “{template.action}”
                </p>
              </div>
              <Button
                className="shrink-0 rounded-pill text-sm"
                onClick={() => {
                  void copyPhrase(template.action);
                }}
                variant="ghost"
              >
                <Icon name={isCopied ? "check" : "copy"} size={16} />
                <span>{isCopied ? strings.copiedPhrase : strings.copyPhrase}</span>
              </Button>
            </li>
          );
        })}
      </ul>
      <p className="mt-4 text-sm text-inkMuted" role="note">
        {strings.setupAlexaRoutineNote}
      </p>
    </section>
  );
}
