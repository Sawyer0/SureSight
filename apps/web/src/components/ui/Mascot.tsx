"use client";

import { useEffect, useState } from "react";
import {
  getMascotAssetSrc,
  resolveMascotSeason,
  type MascotSeasonConfig,
} from "@/shared/mascot-season";
import { strings } from "@/strings";

export type MascotPose = "wave" | "clear" | "package" | "lantern" | "zzz" | "inspect" | "lost";

type MascotProps = {
  pose: MascotPose;
  size?: number;
  decorative?: boolean;
  className?: string;
};

const ALT_BY_POSE: Record<MascotPose, string> = {
  wave: strings.mascotAltWave,
  clear: strings.mascotAltClear,
  package: strings.mascotAltPackage,
  lantern: strings.mascotAltLantern,
  zzz: strings.mascotAltZzz,
  inspect: strings.mascotAltInspect,
  lost: strings.mascotAltLost,
};

const POSE_ANIMATION_CLASS: Record<MascotPose, string> = {
  wave: "mascot-wave",
  clear: "mascot-breathe",
  package: "mascot-package",
  lantern: "mascot-lantern",
  zzz: "mascot-sleep",
  inspect: "mascot-inspect",
  lost: "mascot-lost",
};

const DEFAULT_SEASON = resolveMascotSeason(new Date(Date.UTC(2026, 5, 1)));

/* eslint-disable @next/next/no-img-element -- Static local transparent PNG mascot poses sized via width/height. */
export function Mascot({ pose, size = 96, decorative = false, className }: MascotProps) {
  const [season, setSeason] = useState<MascotSeasonConfig>(DEFAULT_SEASON);

  useEffect(() => {
    setSeason(resolveMascotSeason(new Date()));
  }, []);

  const src = getMascotAssetSrc(pose, season);

  return (
    <span
      aria-hidden={decorative ? "true" : undefined}
      className={`relative inline-flex shrink-0 items-center justify-center${className ? ` ${className}` : ""}`}
      style={{ width: size, height: size }}
    >
      {pose === "lantern" && (
        <span
          aria-hidden="true"
          className="mascot-lantern-glow pointer-events-none absolute left-[10%] top-[44%] h-[34%] w-[34%] rounded-pill"
        />
      )}
      <img
        alt={decorative ? "" : ALT_BY_POSE[pose]}
        className={`relative h-full w-full select-none object-contain ${POSE_ANIMATION_CLASS[pose]}`}
        decoding="async"
        height={size}
        src={src}
        width={size}
      />
    </span>
  );
}
