export type MascotSeasonId = "neutral" | "holiday";

export type MascotSeasonConfig = Readonly<{
  id: MascotSeasonId;
  label: string;
  garmentPieces: readonly [string, string] | null;
  assetBasePath: string;
}>;

export const DEFAULT_MASCOT_SEASON_ID: MascotSeasonId = "neutral";

const SEASON_CONFIGS: Record<MascotSeasonId, MascotSeasonConfig> = {
  neutral: {
    id: "neutral",
    label: "Default",
    garmentPieces: null,
    assetBasePath: "/mascot/neutral",
  },
  holiday: {
    id: "holiday",
    label: "Christmas",
    garmentPieces: ["Santa hat", "striped knit scarf"],
    assetBasePath: "/mascot/holiday",
  },
};

export function resolveMascotSeason(date: Date = new Date()): MascotSeasonConfig {
  const month = date.getUTCMonth() + 1;
  if (month === 12 || month === 1) {
    return SEASON_CONFIGS.holiday;
  }
  return SEASON_CONFIGS[DEFAULT_MASCOT_SEASON_ID];
}

export function getMascotAssetSrc(
  pose: "wave" | "clear" | "package" | "lantern" | "zzz" | "inspect" | "lost",
  season: MascotSeasonConfig = resolveMascotSeason(),
): string {
  return `${season.assetBasePath}/pip-${pose}.png`;
}
