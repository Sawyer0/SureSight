"use client";

import { useState, type FormEvent } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import { strings } from "@/strings";

export function LoginView() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [codeRequested, setCodeRequested] = useState(false);
  const [busy, setBusy] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  async function requestCode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setErrorMessage(null);
    try {
      await api.requestEmailCode(email.trim());
      setCodeRequested(true);
    } catch {
      setErrorMessage(strings.loginCodeSendError);
    } finally {
      setBusy(false);
    }
  }

  async function verifyCode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setErrorMessage(null);
    try {
      await api.verifyEmailCode(email.trim(), code);
      window.dispatchEvent(new Event("suresight:session-changed"));
      router.replace(safeReturnTo(searchParams.get("returnTo")));
      router.refresh();
    } catch {
      setErrorMessage(strings.loginGenericError);
    } finally {
      setBusy(false);
    }
  }

  return <section className="card mx-auto mt-10 max-w-lg p-6 sm:p-8" aria-labelledby="login-title">
    <h1 id="login-title" className="text-2xl font-bold">{strings.loginTitle}</h1>
    {!codeRequested ? <form className="mt-6 grid gap-4" onSubmit={(event) => void requestCode(event)}>
      <label className="grid gap-2 font-semibold" htmlFor="login-email">{strings.loginEmail}
        <input autoComplete="email" className="min-h-12 rounded-lg border border-line px-3 font-normal" id="login-email" name="email" onChange={(event) => setEmail(event.currentTarget.value)} required type="email" value={email} />
      </label>
      <button className="button button-primary" disabled={busy} type="submit">{strings.sendCode}</button>
    </form> : <form className="mt-6 grid gap-4" onSubmit={(event) => void verifyCode(event)}>
      <p aria-live="polite" className="text-slate-700" role="status">{strings.codeSent}</p>
      <p className="text-sm text-slate-600">{strings.loginCodeHelp}</p>
      <label className="grid gap-2 font-semibold" htmlFor="login-code">{strings.loginCode}
        <input autoComplete="one-time-code" className="min-h-12 rounded-lg border border-line px-3 font-normal tracking-[0.25em]" id="login-code" inputMode="numeric" maxLength={6} name="code" onChange={(event) => setCode(event.currentTarget.value.replace(/\D/g, "").slice(0, 6))} pattern="[0-9]{6}" required value={code} />
      </label>
      <button className="button button-primary" disabled={busy || code.length !== 6} type="submit">{strings.verifyCode}</button>
      <button className="min-h-11 justify-self-start text-sm font-semibold text-accent underline" disabled={busy} onClick={() => { setCodeRequested(false); setCode(""); setErrorMessage(null); }} type="button">{strings.sendCode}</button>
    </form>}
    {errorMessage !== null && <p className="mt-4 rounded-lg bg-amber-50 p-3 text-warning" role="alert">{errorMessage}</p>}
  </section>;
}

function safeReturnTo(value: string | null): string {
  if (value === null || !value.startsWith("/") || value.startsWith("//")) return "/";
  try {
    const parsed = new URL(value, window.location.origin);
    if (parsed.origin !== window.location.origin) return "/";
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return "/";
  }
}
