"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";
import { Icon } from "@/components/ui/Icon";
import { strings } from "@/strings";

export function SessionActions() {
  const router = useRouter();
  const [authenticated, setAuthenticated] = useState(false);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    const refreshSession = () => {
      void api.me()
        .then(() => { if (active) setAuthenticated(true); })
        .catch(() => { if (active) setAuthenticated(false); });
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
      window.dispatchEvent(new Event("suresight:session-changed"));
      router.replace("/login");
      router.refresh();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex items-center">
      {authenticated ? (
        <button
          className="inline-flex min-h-touch items-center gap-1.5 rounded-control px-3 text-sm font-semibold text-inkMuted transition-colors hover:bg-surfaceSubtle hover:text-ink disabled:opacity-55 pressable"
          disabled={busy}
          onClick={() => void signOut()}
          type="button"
        >
          <Icon name="logOut" size={18} />
          <span>{strings.signOut}</span>
        </button>
      ) : (
        <Link
          className="inline-flex min-h-touch items-center gap-1.5 rounded-control bg-accentSoft px-3.5 text-sm font-semibold text-accent no-underline transition-colors hover:brightness-95 pressable"
          href="/login"
        >
          <Icon name="logIn" size={18} />
          <span>{strings.signIn}</span>
        </Link>
      )}
      {failed && <span className="sr-only" role="alert">{strings.signOutError}</span>}
    </div>
  );
}
