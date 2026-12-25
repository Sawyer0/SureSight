"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { api, type AuthMe, type DashboardCamera, type HomeStatus } from "@/lib/api";
import { PushNotificationsPanel } from "@/components/PushNotificationsPanel";
import { AlexaRoutineTemplates } from "@/components/AlexaRoutineTemplates";
import { buttonClasses } from "@/components/ui/Button";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { Icon } from "@/components/ui/Icon";
import { InlineAlert } from "@/components/ui/InlineAlert";
import { Skeleton } from "@/components/ui/Skeleton";
import { strings } from "@/strings";

export function SetupView() {
  const [member, setMember] = useState<AuthMe | null>(null);
  const [status, setStatus] = useState<HomeStatus | null>(null);
  const [cameras, setCameras] = useState<DashboardCamera[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    void Promise.all([api.me(), api.homeStatus()])
      .then(async ([identity, home]) => {
        if (!active) return;
        setMember(identity);
        setStatus(home);
        const dashboard = await api.cameraDashboard(home.homeId);
        if (active) setCameras(dashboard.cameras);
      })
      .catch(() => {
        if (active) setFailed(true);
      });
    return () => {
      active = false;
    };
  }, []);

  if (failed) {
    return (
      <div className="mt-6">
        <InlineAlert role="alert" tone="warn">
          {strings.setupLoadError}
        </InlineAlert>
      </div>
    );
  }

  if (member === null || status === null || cameras === null) {
    return (
      <div aria-live="polite" className="mt-6 grid gap-4" role="status">
        <span className="sr-only">{strings.loading}</span>
        <Skeleton className="h-6 w-52" />
        <Skeleton className="h-2.5 w-full rounded-pill" />
        <Skeleton className="h-16 w-full" />
        <Skeleton className="h-16 w-full" />
      </div>
    );
  }

  const ringConnected = status.ring.status === "active";
  const hasCameras = cameras.length > 0;
  const steps = [
    {
      title: strings.setupEmailTitle,
      detail: member.email,
      done: member.email.length > 0,
    },
    {
      title: strings.setupRingTitle,
      detail: ringConnected ? strings.setupRingDone : strings.setupRingPending,
      done: ringConnected,
      href: "/link",
    },
    {
      title: strings.setupCameraTitle,
      detail: hasCameras ? strings.setupCameraDone(cameras.length) : strings.setupCameraPending,
      done: hasCameras,
      href: "/link",
    },
    {
      title: strings.setupFirstCheckTitle,
      detail: hasCameras ? strings.setupFirstCheckDone : strings.setupFirstCheckPending,
      done: hasCameras,
      href: "/",
    },
  ];
  const completedCount = steps.filter((step) => step.done).length;
  const progressPercent = Math.round((completedCount / steps.length) * 100);

  return (
    <div className="mt-6 grid gap-10 pb-4">
      <section aria-labelledby="setup-steps-heading">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-xl font-bold tracking-tight text-ink" id="setup-steps-heading">
            {strings.setupStepsTitle}
          </h2>
          <span className="tabular-nums text-sm font-semibold text-accent">
            {strings.setupProgressLabel(completedCount, steps.length)}
          </span>
        </div>
        <p className="mt-2 text-sm leading-6 text-inkMuted">{strings.setupTimeEstimate}</p>

        <div
          aria-label={strings.setupProgressLabel(completedCount, steps.length)}
          aria-valuemax={steps.length}
          aria-valuemin={0}
          aria-valuenow={completedCount}
          className="mt-4 h-2 w-full overflow-hidden rounded-pill bg-surfaceSubtle"
          role="progressbar"
        >
          <div
            className="h-full rounded-pill bg-accent transition-[width] duration-300"
            style={{ width: `${progressPercent}%` }}
          />
        </div>

        <ol className="mt-6 divide-y divide-line border-t border-line">
          {steps.map((step, index) => (
            <li key={step.title} className="py-5">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="flex items-start gap-3.5">
                  <span
                    aria-hidden="true"
                    className={`mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-pill tabular-nums text-xs font-bold ${
                      step.done
                        ? "bg-statusOk text-accentInk"
                        : "bg-surfaceSubtle text-inkMuted"
                    }`}
                  >
                    {step.done ? <Icon name="check" size={14} /> : index + 1}
                  </span>
                  <div>
                    <h3 className="font-semibold text-ink">
                      {index + 1}. {step.title}
                    </h3>
                    <p className="mt-1 text-sm text-inkMuted">{step.detail}</p>
                  </div>
                </div>
                <StatusBadge
                  label={step.done ? strings.setupComplete : strings.setupNext}
                  tone={step.done ? "ok" : "neutral"}
                />
              </div>
              {!step.done && step.href !== undefined && (
                <Link className={buttonClasses("secondary", "mt-3 ml-10 rounded-pill px-5")} href={step.href}>
                  <span>{index === 1 ? strings.connectRing : strings.setupChooseCameras}</span>
                  <Icon name="chevronRight" size={16} />
                </Link>
              )}
            </li>
          ))}
        </ol>
      </section>

      <section aria-labelledby="setup-iphone-heading" className="border-t border-line pt-7">
        <h2 className="text-xl font-bold tracking-tight text-ink" id="setup-iphone-heading">
          {strings.setupIphoneTitle}
        </h2>
        <p className="mt-2 text-sm leading-6 text-inkMuted">{strings.setupIphoneDescription}</p>
        <ol className="mt-3 list-decimal space-y-1.5 pl-5 text-sm text-ink">
          <li>{strings.setupIphoneStepOne}</li>
          <li>{strings.setupIphoneStepTwo}</li>
          <li>{strings.setupIphoneStepThree}</li>
        </ol>
      </section>

      <div className="border-t border-line pt-7">
        <PushNotificationsPanel member={member} />
      </div>

      <div className="border-t border-line pt-7">
        <AlexaRoutineTemplates />
      </div>

      <p className="text-sm text-inkMuted">
        {strings.setupFirstCheckNote}{" "}
        <Link className="font-semibold text-accent underline-offset-4 hover:underline" href="/">
          {strings.homeTitle}
        </Link>
      </p>
    </div>
  );
}
