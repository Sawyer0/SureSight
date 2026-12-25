import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { DesignSystemSheet } from "@/components/design-system/DesignSystemSheet";

export const metadata: Metadata = {
  title: "Design System - SureSight",
  robots: { index: false, follow: false },
};

export default function DesignSystemPage() {
  if (process.env.NODE_ENV === "production") {
    notFound();
  }
  return <DesignSystemSheet />;
}
