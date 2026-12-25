"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";
import { Icon } from "@/components/ui/Icon";
import { strings } from "@/strings";

export function SessionActions({ compact = false }: { compact?: boolean }) {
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
    <div className="flex items-center justify-center">
      {authenticated ? (
        <button
          aria-label={compact ? strings.signOut : undefined}
          className={`inline-flex min-h-touch items-center justify-center gap-2 rounded-pill text-sm font-semibold text-inkMuted transition-colors hover:bg-surfaceSubtle hover:text-ink disabled:opacity-55 pressable ${
            compact ? "w-11 px-0" : "px-3.5"
          }`}
          disabled={busy}
          onClick={() => void signOut()}
          title={compact ? strings.signOut : undefined}
          type="button"
        >
          <Icon name="logOut" size={18} />
          {!compact && <span>{strings.signOut}</span>}
        </button>
      ) : (
        <Link
          aria-label={compact ? strings.signIn : undefined}
          className={`inline-flex min-h-touch items-center justify-center gap-2 rounded-pill bg-accentSoft text-sm font-semibold text-accent no-underline transition-colors hover:brightness-95 pressable ${
            compact ? "w-11 px-0" : "px-3.5"
          }`}
          href="/login"
          title={compact ? strings.signIn : undefined}
        >
          <Icon name="logIn" size={18} />
          {!compact && <span>{strings.signIn}</span>}
        </Link>
      )}
      {failed && <span className="sr-only" role="alert">{strings.signOutError}</span>}
    </div>
  );
}
