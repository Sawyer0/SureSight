"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { api, type AuthMe } from "@/lib/api";
import { PushNotificationsPanel } from "@/components/PushNotificationsPanel";
import { ConditionAlertSettings } from "@/components/ConditionAlertSettings";
import { ThemeToggle } from "@/components/shell/ThemeToggle";
import { Card } from "@/components/ui/Card";
import { Button, buttonClasses } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { InlineAlert } from "@/components/ui/InlineAlert";
import { Skeleton } from "@/components/ui/Skeleton";
import { strings } from "@/strings";

export function SettingsView() {
  const [member, setMember] = useState<AuthMe | null>(null);
  const [loading, setLoading] = useState(true);
  const [deletionPhrase, setDeletionPhrase] = useState("");
  const [deletionBusy, setDeletionBusy] = useState(false);
  const [deletionMessage, setDeletionMessage] = useState("");
  const [deletionError, setDeletionError] = useState(false);
  const [requireChangeReview, setRequireChangeReview] = useState<boolean | null>(null);
  const [reviewSaving, setReviewSaving] = useState(false);
  const [reviewError, setReviewError] = useState(false);

  useEffect(() => {
    let active = true;
    void api
      .me()
      .then((value) => {
        if (active) setMember(value);
      })
      .catch(() => {
        if (active) setMember(null);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    void api
      .changeReviewPreference()
      .then((value) => {
        if (active) setRequireChangeReview(value.require_change_review);
      })
      .catch(() => {
        if (active) setReviewError(true);
      });
    return () => {
      active = false;
    };
  }, []);

  if (loading) {
    return (
      <div aria-live="polite" className="mt-6 grid gap-5 sm:grid-cols-2" role="status">
        <span className="sr-only">{strings.loading}</span>
        <Card className="grid gap-3 p-6 sm:col-span-2">
          <Skeleton className="h-6 w-36" />
          <Skeleton className="h-12 w-full" />
        </Card>
        <Card className="grid gap-3 p-6">
          <Skeleton className="h-6 w-48" />
          <Skeleton className="h-12 w-full" />
        </Card>
        <Card className="grid gap-3 p-6">
          <Skeleton className="h-6 w-48" />
          <Skeleton className="h-12 w-full" />
        </Card>
      </div>
    );
  }

  if (member === null) {
    return (
      <div className="mt-6 grid gap-5">
        <Card className="p-6">
          <h2 className="text-lg font-bold text-ink">{strings.appearanceTitle}</h2>
          <p className="mt-1.5 text-sm text-inkMuted">{strings.appearanceDescription}</p>
          <div className="mt-4">
            <ThemeToggle />
          </div>
        </Card>
        <Card className="p-6">
          <p className="text-ink">{strings.authRequired}</p>
          <Link className={buttonClasses("primary", "mt-4")} href="/login">
            {strings.signIn}
          </Link>
        </Card>
      </div>
    );
  }

  const holderHome = member.memberships.find((membership) => membership.role === "holder");

  async function deleteAccount(): Promise<void> {
    if (holderHome === undefined || deletionPhrase !== "DELETE MY DATA" || deletionBusy) return;
    setDeletionBusy(true);
    setDeletionError(false);
    setDeletionMessage("");
    try {
      const result = await api.deleteAccount(holderHome.home_id, deletionPhrase);
      setDeletionMessage(
        result.confirmation_email_sent
          ? strings.accountDeletionComplete
          : strings.accountDeletionEmailFailed,
      );
      setDeletionPhrase("");
    } catch {
      setDeletionError(true);
    } finally {
      setDeletionBusy(false);
    }
  }

  async function updateReviewPreference(value: boolean): Promise<void> {
    if (reviewSaving) return;
    setReviewSaving(true);
    setReviewError(false);
    try {
      const saved = await api.updateChangeReviewPreference(value);
      setRequireChangeReview(saved.require_change_review);
    } catch {
      setReviewError(true);
    } finally {
      setReviewSaving(false);
    }
  }

  return (
    <div className="mt-6 grid gap-5 sm:grid-cols-2">
      {/* Appearance */}
      <Card aria-labelledby="appearance-title" className="p-5 sm:col-span-2 sm:p-6">
        <h2 className="text-lg font-bold text-ink" id="appearance-title">
          {strings.appearanceTitle}
        </h2>
        <p className="mt-1.5 text-sm text-inkMuted">{strings.appearanceDescription}</p>
        <div className="mt-4">
          <ThemeToggle />
        </div>
      </Card>

      {/* Notifications */}
      <PushNotificationsPanel member={member} />
      {holderHome !== undefined && <ConditionAlertSettings homeId={holderHome.home_id} />}

      {/* Change Review */}
      <Card aria-labelledby="change-review-title" className="p-5 sm:col-span-2 sm:p-6">
        <div className="flex items-start gap-3">
          <span
            aria-hidden="true"
            className="mt-0.5 inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-control bg-accentSoft text-accent"
          >
            <Icon name="shield" size={20} />
          </span>
          <div className="min-w-0 flex-1">
            <h2 className="text-lg font-bold text-ink" id="change-review-title">
              {strings.changeReviewTitle}
            </h2>
            <p className="mt-1.5 text-sm leading-6 text-inkMuted">
              {strings.changeReviewDescription}
            </p>
            {requireChangeReview === null ? (
              <p className="mt-4 text-sm text-inkMuted" role="status">
                {reviewError ? strings.changeReviewLoadError : strings.loading}
              </p>
            ) : (
              <label className="mt-4 flex min-h-touch cursor-pointer items-center gap-3 rounded-control border border-line bg-surfaceSubtle px-4 py-3 text-sm font-semibold text-ink">
                <input
                  checked={requireChangeReview}
                  disabled={reviewSaving}
                  onChange={(event) => {
                    void updateReviewPreference(event.target.checked);
                  }}
                  type="checkbox"
                />
                <span>{strings.changeReviewToggle}</span>
              </label>
            )}
            {reviewError && requireChangeReview !== null && (
              <InlineAlert className="mt-3" role="alert" tone="warn">
                {strings.changeReviewSaveError}
              </InlineAlert>
            )}
            {reviewSaving && (
              <p className="mt-3 text-sm text-inkMuted" role="status">
                {strings.changeReviewSaving}
              </p>
            )}
          </div>
        </div>
      </Card>

      {/* Danger Zone */}
      <Card
        aria-labelledby="account-deletion-title"
        className="border-statusDanger/35 bg-statusDangerSoft/30 p-5 sm:col-span-2 sm:p-6"
      >
        <div className="flex items-start gap-3">
          <span
            aria-hidden="true"
            className="mt-0.5 inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-control bg-statusDangerSoft text-statusDanger"
          >
            <Icon name="trash" size={20} />
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-xs font-bold uppercase tracking-wider text-statusDanger">
              {strings.dangerZoneTitle}
            </p>
            <h2 className="mt-1 text-lg font-bold text-ink" id="account-deletion-title">
              {strings.accountDeletionTitle}
            </h2>
            <p className="mt-2 text-sm leading-6 text-inkMuted">
              {strings.accountDeletionDetails}
            </p>
            {holderHome === undefined ? (
              <p className="mt-4 text-sm text-inkMuted">{strings.accountDeletionNotAvailable}</p>
            ) : (
              <form
                className="mt-4 grid gap-3"
                onSubmit={(event) => {
                  event.preventDefault();
                  void deleteAccount();
                }}
              >
                <label
                  className="grid gap-2 text-sm font-semibold text-ink"
                  htmlFor="account-deletion-phrase"
                >
                  {strings.accountDeletionPhraseLabel}
                  <input
                    autoComplete="off"
                    className="max-w-md px-3.5 text-base font-normal"
                    id="account-deletion-phrase"
                    onChange={(event) => {
                      setDeletionPhrase(event.target.value);
                      setDeletionError(false);
                    }}
                    type="text"
                    value={deletionPhrase}
                  />
                </label>
                <Button
                  className="justify-self-start"
                  disabled={deletionBusy || deletionPhrase !== "DELETE MY DATA"}
                  type="submit"
                  variant="danger"
                >
                  <Icon name="trash" size={18} />
                  <span>
                    {deletionBusy ? strings.accountDeletionBusy : strings.accountDeletionButton}
                  </span>
                </Button>
                {deletionError && (
                  <InlineAlert role="alert" tone="danger">
                    {strings.accountDeletionError}
                  </InlineAlert>
                )}
                {deletionMessage !== "" && (
                  <InlineAlert role="status" tone="ok">
                    {deletionMessage}
                  </InlineAlert>
                )}
              </form>
            )}
          </div>
        </div>
      </Card>
    </div>
  );
}
