import type { MetadataRoute } from "next";
import { palette } from "@/shared/design-tokens";
import { strings } from "@/strings";

export default function manifest(): MetadataRoute.Manifest {
  return {
    name: strings.brand,
    short_name: strings.brand,
    description: strings.appDescription,
    start_url: "/",
    display: "standalone",
    background_color: palette.light.bg,
    theme_color: palette.light.accent,
    icons: [
      { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png" },
      { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png" },
      { src: "/icons/icon-maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
  };
}
