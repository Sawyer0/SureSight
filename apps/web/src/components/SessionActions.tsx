"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";
import { strings } from "@/strings";

export function SessionActions() {
  const router = useRouter();
  const [authenticated, setAuthenticated] = useState(false);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let active = true;
    const refreshSession = () => {
      void api.me().then(() => { if (active) setAuthenticated(true); }).catch(() => { if (active) setAuthenticated(false); });
    };
    refreshSession();
    window.addEventListener("suresight:session-changed", refreshSession);
    return () => {
      active = false;
      window.removeEventListener("suresight:session-changed", refreshSession);
    };
  }, []);

  async function signOut() {
    setBusy(true);
    setFailed(false);
    try {
      await api.logout();
      setAuthenticated(false);
      router.replace("/login");
      router.refresh();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  return <div className="flex items-center gap-4">
    {authenticated ? <>
      <Link className="text-accent underline-offset-4 hover:underline" href="/settings">{strings.settingsLink}</Link>
      <button className="font-semibold text-accent underline-offset-4 hover:underline" disabled={busy} onClick={() => void signOut()} type="button">{strings.signOut}</button>
    </> : <Link className="text-accent underline-offset-4 hover:underline" href="/login">{strings.signIn}</Link>}
    {failed && <span className="sr-only" role="alert">{strings.signOutError}</span>}
  </div>;
}
