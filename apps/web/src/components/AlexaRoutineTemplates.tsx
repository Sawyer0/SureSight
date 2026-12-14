import { strings } from "@/strings";

/** Acceptance reference: camera-status-dashboard / V1 includes routine guidance and settings. */
export function AlexaRoutineTemplates() {
  const templates = [
    { title: strings.routineCameraOverview, action: strings.setupAlexaPhraseCameras },
    { title: strings.routineCameraAttention, action: strings.setupAlexaPhraseAttention },
    { title: strings.routinePackageWaiting, action: strings.setupAlexaPhrasePackage },
  ];

  return <section className="card p-6" aria-labelledby="routine-templates-heading">
    <h2 id="routine-templates-heading" className="text-xl font-bold">{strings.setupAlexaTitle}</h2>
    <p className="mt-3 text-sm leading-6 text-slate-600">{strings.routineTemplatesDescription}</p>
    <ul className="mt-4 grid gap-3 sm:grid-cols-3">
      {templates.map((template) => <li key={template.title} className="rounded-xl border border-line p-4">
        <h3 className="font-semibold">{template.title}</h3>
        <p className="mt-2 text-sm text-slate-600">{strings.routineTemplateAction}</p>
        <p className="mt-1 text-sm font-medium">“{template.action}”</p>
      </li>)}
    </ul>
    <p className="mt-4 text-sm text-slate-600" role="note">{strings.setupAlexaRoutineNote}</p>
  </section>;
}
