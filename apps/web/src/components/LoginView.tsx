"use client";

import { useState, type FormEvent } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/Button";
import { Mascot } from "@/components/ui/Mascot";
import { InlineAlert } from "@/components/ui/InlineAlert";
import { strings } from "@/strings";

export function LoginView() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const creatingAccount = searchParams.get("mode") === "create";
  const createAccountHref = `/login?mode=create&returnTo=${encodeURIComponent(safeReturnTo(searchParams.get("returnTo")))}`;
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

  return (
    <section aria-labelledby="login-title" className="mx-auto mt-6 max-w-sm px-2 sm:mt-12">
      <div className="flex flex-col items-center text-center">
        <Mascot decorative pose="wave" size={140} />
        <h1 className="mt-4 text-3xl font-bold tracking-tight text-ink" id="login-title">
          {creatingAccount ? strings.createAccountTitle : strings.loginTitle}
        </h1>
      </div>

      {!codeRequested ? (
        <form className="mt-6 grid gap-4" onSubmit={(event) => void requestCode(event)}>
          <label className="grid gap-2 text-sm font-semibold text-ink" htmlFor="login-email">
            {strings.loginEmail}
            <input
              autoComplete="email"
              className="px-3.5 text-base font-normal"
              id="login-email"
              name="email"
              onChange={(event) => setEmail(event.currentTarget.value)}
              required
              type="email"
              value={email}
            />
          </label>
          <Button className="w-full" disabled={busy} type="submit">
            {creatingAccount ? strings.createAccountCode : strings.sendCode}
          </Button>
          {!creatingAccount && (
            <p className="text-center text-sm text-inkMuted">
              {strings.createAccountHelp} <Link className="font-semibold text-accent underline-offset-4 hover:underline" href={createAccountHref}>{strings.createAccount}</Link>
            </p>
          )}
        </form>
      ) : (
        <form className="mt-6 grid gap-4" onSubmit={(event) => void verifyCode(event)}>
          <InlineAlert live="polite" role="status" tone="ok">
            {creatingAccount ? strings.createAccountCodeSent : strings.codeSent}
          </InlineAlert>
          <p className="text-sm text-inkMuted">{strings.loginCodeHelp}</p>
          <label className="grid gap-2 text-sm font-semibold text-ink" htmlFor="login-code">
            {strings.loginCode}
            <input
              autoComplete="one-time-code"
              className="px-3.5 text-center text-xl font-semibold tabular-nums tracking-[0.3em]"
              id="login-code"
              inputMode="numeric"
              maxLength={6}
              name="code"
              onChange={(event) =>
                setCode(event.currentTarget.value.replace(/\D/g, "").slice(0, 6))
              }
              pattern="[0-9]{6}"
              required
              type="text"
              value={code}
            />
          </label>
          <Button className="w-full" disabled={busy || code.length !== 6} type="submit">
            {strings.verifyCode}
          </Button>
          <button
            className="min-h-touch justify-self-center rounded-control px-3 text-sm font-semibold text-accent underline-offset-4 hover:underline disabled:opacity-55"
            disabled={busy}
            onClick={() => {
              setCodeRequested(false);
              setCode("");
              setErrorMessage(null);
            }}
            type="button"
          >
            {creatingAccount ? strings.createAccountCode : strings.sendCode}
          </button>
        </form>
      )}

      {errorMessage !== null && (
        <InlineAlert className="mt-4" role="alert" tone="warn">
          {errorMessage}
        </InlineAlert>
      )}
    </section>
  );
}

function safeReturnTo(value: string | null): string {
  if (value === null || !value.startsWith("/") || value.startsWith("//")) return "/";
  try {
    const parsed = new URL(value, "https://suresight.invalid");
    if (parsed.origin !== "https://suresight.invalid") return "/";
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return "/";
  }
}
