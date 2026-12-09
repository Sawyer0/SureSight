"use client";

import { useState, type FormEvent } from "react";
import { api } from "@/lib/api";
import { strings } from "@/strings";

export function PhoneVerificationPanel({ phoneE164, phoneVerified }: { phoneE164: string | null; phoneVerified: boolean }) {
  const [phone, setPhone] = useState(phoneE164 ?? "");
  const [phoneCode, setPhoneCode] = useState("");
  const [phoneCodeSent, setPhoneCodeSent] = useState(false);
  const [phoneError, setPhoneError] = useState<"generic" | "unavailable" | null>(null);
  const [verified, setVerified] = useState(phoneVerified);
  const [phoneBusy, setPhoneBusy] = useState(false);

  async function requestCode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPhoneBusy(true);
    setPhoneError(null);
    try {
      await api.requestPhoneCode(phone.trim());
      setPhoneCodeSent(true);
      setPhoneCode("");
    } catch (error) {
      setPhoneError(api.httpStatus(error) === 503 ? "unavailable" : "generic");
    } finally {
      setPhoneBusy(false);
    }
  }

  async function verifyCode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPhoneBusy(true);
    setPhoneError(null);
    try {
      await api.verifyPhoneCode(phoneCode);
      setVerified(true);
      setPhoneCodeSent(false);
      setPhoneCode("");
    } catch {
      setPhoneError("generic");
    } finally {
      setPhoneBusy(false);
    }
  }

  return <section className="card p-6" aria-labelledby="phone-heading">
    <h2 id="phone-heading" className="text-xl font-bold">{strings.phoneTitle}</h2>
    {verified ? <p className="mt-4 rounded-lg bg-accentSoft px-4 py-3 font-semibold" role="status">{strings.phoneVerified}</p> : <>
      <form className="mt-5 grid gap-4" onSubmit={(event) => void (phoneCodeSent ? verifyCode(event) : requestCode(event))}>
        {!phoneCodeSent ? <>
          <label className="grid gap-2 font-semibold" htmlFor="phone-number">{strings.phoneNumber}
            <input autoComplete="tel" className="min-h-12 rounded-lg border border-line px-3 font-normal" id="phone-number" onChange={(event) => setPhone(event.currentTarget.value)} pattern="\+[1-9][0-9]{7,14}" placeholder="+12025550123" required type="tel" value={phone} />
          </label>
          <button className="button button-primary" disabled={phoneBusy} type="submit">{strings.sendPhoneCode}</button>
        </> : <>
          <p className="text-sm text-slate-600">{strings.phoneCodeSent}</p>
          <label className="grid gap-2 font-semibold" htmlFor="phone-code">{strings.phoneCode}
            <input autoComplete="one-time-code" className="min-h-12 rounded-lg border border-line px-3 font-normal tracking-[0.25em]" id="phone-code" inputMode="numeric" maxLength={6} onChange={(event) => setPhoneCode(event.currentTarget.value.replace(/\D/g, "").slice(0, 6))} pattern="[0-9]{6}" required value={phoneCode} />
          </label>
          <button className="button button-primary" disabled={phoneBusy || phoneCode.length !== 6} type="submit">{strings.verifyPhoneCode}</button>
          <button className="min-h-11 justify-self-start text-sm font-semibold text-accent underline" disabled={phoneBusy} onClick={() => { setPhoneCodeSent(false); setPhoneCode(""); setPhoneError(null); }} type="button">{strings.resendPhoneCode}</button>
        </>}
      </form>
      {phoneError !== null && <p className="mt-4 rounded-lg bg-amber-50 p-3 text-warning" role="alert">{phoneError === "unavailable" ? strings.phoneUnavailable : strings.phoneError}</p>}
    </>}
  </section>;
}
