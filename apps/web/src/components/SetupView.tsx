"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { api, type AuthMe, type DashboardCamera, type HomeStatus } from "@/lib/api";
import { PushNotificationsPanel } from "@/components/PushNotificationsPanel";
import { AlexaRoutineTemplates } from "@/components/AlexaRoutineTemplates";
import { strings } from "@/strings";

export function SetupView() {
  const [member, setMember] = useState<AuthMe | null>(null);
  const [status, setStatus] = useState<HomeStatus | null>(null);
  const [cameras, setCameras] = useState<DashboardCamera[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    void Promise.all([api.me(), api.homeStatus()]).then(async ([identity, home]) => {
      if (!active) return;
      setMember(identity);
      setStatus(home);
      const dashboard = await api.cameraDashboard(home.homeId);
      if (active) setCameras(dashboard.cameras);
    }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, []);

  if (failed) return <p className="mt-8 rounded-xl bg-white p-5 text-warning" role="alert">{strings.setupLoadError}</p>;
  if (member === null || status === null || cameras === null) return <p className="mt-8 text-slate-600" role="status">{strings.loading}</p>;

  const ringConnected = status.ring.status === "active";
  const hasCameras = cameras.length > 0;
  const steps = [
    { title: strings.setupEmailTitle, detail: member.email, done: member.email.length > 0 },
    { title: strings.setupRingTitle, detail: ringConnected ? strings.setupRingDone : strings.setupRingPending, done: ringConnected, href: "/link" },
    { title: strings.setupCameraTitle, detail: hasCameras ? strings.setupCameraDone(cameras.length) : strings.setupCameraPending, done: hasCameras, href: "/link" },
    { title: strings.setupFirstCheckTitle, detail: hasCameras ? strings.setupFirstCheckDone : strings.setupFirstCheckPending, done: hasCameras, href: "/" },
  ];

  return <div className="mt-8 grid gap-5">
    <section className="card p-6" aria-labelledby="setup-steps-heading">
      <h2 id="setup-steps-heading" className="text-xl font-bold">{strings.setupStepsTitle}</h2>
      <p className="mt-2 text-sm leading-6 text-slate-600">{strings.setupTimeEstimate}</p>
      <ol className="mt-5 grid gap-3">
        {steps.map((step, index) => <li className="rounded-xl border border-line p-4" key={step.title}>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h3 className="font-semibold">{index + 1}. {step.title}</h3>
              <p className="mt-1 text-sm text-slate-600">{step.detail}</p>
            </div>
            <span className={step.done ? "text-sm font-semibold text-accent" : "text-sm font-semibold text-slate-600"}>
              {step.done ? strings.setupComplete : strings.setupNext}
            </span>
          </div>
          {!step.done && step.href !== undefined && <Link className="button button-secondary mt-3 inline-flex" href={step.href}>{index === 1 ? strings.connectRing : strings.setupChooseCameras}</Link>}
        </li>)}
      </ol>
    </section>

    <section className="card p-6" aria-labelledby="setup-iphone-heading">
      <h2 id="setup-iphone-heading" className="text-xl font-bold">{strings.setupIphoneTitle}</h2>
      <p className="mt-3 text-sm leading-6 text-slate-600">{strings.setupIphoneDescription}</p>
      <ol className="mt-3 list-decimal space-y-1 pl-5 text-sm text-slate-700">
        <li>{strings.setupIphoneStepOne}</li>
        <li>{strings.setupIphoneStepTwo}</li>
        <li>{strings.setupIphoneStepThree}</li>
      </ol>
    </section>

    <PushNotificationsPanel member={member} />

    <AlexaRoutineTemplates />

    <p className="text-sm text-slate-600">{strings.setupFirstCheckNote} <Link className="text-accent underline-offset-4 hover:underline" href="/">{strings.homeTitle}</Link></p>
  </div>;
}
