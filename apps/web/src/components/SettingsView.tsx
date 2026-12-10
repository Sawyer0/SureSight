"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { api, type AuthMe } from "@/lib/api";
import { PhoneVerificationPanel } from "@/components/PhoneVerificationPanel";
import { PushNotificationsPanel } from "@/components/PushNotificationsPanel";
import { strings } from "@/strings";

export function SettingsView() {
  const [member, setMember] = useState<AuthMe | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let active = true;
    void api.me().then((value) => { if (active) setMember(value); }).catch(() => {
      if (active) setMember(null);
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);

  if (loading) return <p className="mt-8" role="status">{strings.loading}</p>;
  if (member === null) return <section className="card mt-8 p-6"><p>{strings.authRequired}</p><Link className="button button-primary mt-4" href="/login">{strings.signIn}</Link></section>;

  return <div className="mt-8 grid gap-5 sm:grid-cols-2">
    <PhoneVerificationPanel phoneE164={member.phone_e164} phoneVerified={member.phone_verified_at !== null} />
    <PushNotificationsPanel member={member} />
  </div>;
}
