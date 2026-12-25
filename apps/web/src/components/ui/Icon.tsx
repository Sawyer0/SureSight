import type { SVGProps } from "react";

export type IconName =
  | "home"
  | "activity"
  | "setup"
  | "settings"
  | "link"
  | "camera"
  | "cameraOff"
  | "package"
  | "sun"
  | "moon"
  | "monitor"
  | "check"
  | "alert"
  | "refresh"
  | "copy"
  | "chevronDown"
  | "chevronRight"
  | "video"
  | "shield"
  | "bell"
  | "logOut"
  | "logIn"
  | "trash"
  | "sparkles"
  | "lightbulb"
  | "externalLink";

type IconProps = SVGProps<SVGSVGElement> & {
  name: IconName;
  size?: number;
};

export function Icon({ name, size = 20, className, ...props }: IconProps) {
  return (
    <svg
      aria-hidden="true"
      className={className}
      fill="none"
      height={size}
      stroke="currentColor"
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={1.85}
      viewBox="0 0 24 24"
      width={size}
      {...props}
    >
      {renderPaths(name)}
    </svg>
  );
}

function renderPaths(name: IconName) {
  switch (name) {
    case "home":
      return (
        <>
          <path d="M3 10.5 12 3l9 7.5" />
          <path d="M5 9.5V19a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9.5" />
          <path d="M9.5 20v-6h5v6" />
        </>
      );
    case "activity":
      return (
        <>
          <path d="M18 8a6 6 0 1 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9" />
          <path d="M10.3 21a2 2 0 0 0 3.4 0" />
        </>
      );
    case "setup":
      return (
        <>
          <rect height="16" rx="3" width="16" x="4" y="4" />
          <path d="m8.5 12 2.3 2.3L15.8 9" />
        </>
      );
    case "settings":
      return (
        <>
          <circle cx="12" cy="12" r="3" />
          <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.01a1.65 1.65 0 0 0 .99-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h.01a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.01a1.65 1.65 0 0 0 1.51.99H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z" />
        </>
      );
    case "link":
      return (
        <>
          <path d="M10 13a5 5 0 0 0 7.07 0l2.83-2.83a5 5 0 0 0-7.07-7.07L11 4.93" />
          <path d="M14 11a5 5 0 0 0-7.07 0L4.1 13.83a5 5 0 0 0 7.07 7.07L13 19.07" />
        </>
      );
    case "camera":
      return (
        <>
          <rect height="12" rx="2.5" width="14" x="3" y="6" />
          <path d="m17 10 4-2.5v9L17 14" />
        </>
      );
    case "cameraOff":
      return (
        <>
          <path d="M3 3l18 18" />
          <path d="M10.6 6H14a2.5 2.5 0 0 1 2.5 2.5v3.4" />
          <path d="M16.5 16.5A2.5 2.5 0 0 1 14 18H5.5A2.5 2.5 0 0 1 3 15.5v-7A2.5 2.5 0 0 1 5.5 6" />
          <path d="m17 10 4-2.5v9l-2.2-1.4" />
        </>
      );
    case "package":
      return (
        <>
          <path d="M21 8.5 12 3.5 3 8.5v7l9 5 9-5v-7Z" />
          <path d="m3 8.5 9 5 9-5" />
          <path d="M12 13.5V20.5" />
        </>
      );
    case "sun":
      return (
        <>
          <circle cx="12" cy="12" r="4" />
          <path d="M12 2.5v2M12 19.5v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2.5 12h2M19.5 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41" />
        </>
      );
    case "moon":
      return <path d="M20.5 14.5A8.5 8.5 0 1 1 9.5 3.5a6.8 6.8 0 0 0 11 11Z" />;
    case "monitor":
      return (
        <>
          <rect height="13" rx="2" width="18" x="3" y="4" />
          <path d="M8 20h8M12 17v3" />
        </>
      );
    case "check":
      return <path d="m5 12.5 4.5 4.5L19 7.5" />;
    case "alert":
      return (
        <>
          <path d="M12 4 3 19.5h18L12 4Z" />
          <path d="M12 10v4.5M12 17.2h.01" />
        </>
      );
    case "refresh":
      return (
        <>
          <path d="M20 11a8 8 0 1 0-2.34 5.66" />
          <path d="M20 5v6h-6" />
        </>
      );
    case "copy":
      return (
        <>
          <rect height="13" rx="2" width="11" x="9" y="8" />
          <path d="M6 16H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
        </>
      );
    case "chevronDown":
      return <path d="m6 9 6 6 6-6" />;
    case "chevronRight":
      return <path d="m9 6 6 6-6 6" />;
    case "video":
      return (
        <>
          <circle cx="12" cy="12" r="9" />
          <path d="m10 8.5 5.5 3.5L10 15.5v-7Z" />
        </>
      );
    case "shield":
      return (
        <>
          <path d="M12 3 5 6v6c0 4.8 3 8.2 7 9.5 4-1.3 7-4.7 7-9.5V6l-7-3Z" />
          <path d="m9.2 12.2 2 2 3.8-4" />
        </>
      );
    case "bell":
      return (
        <>
          <path d="M18 8a6 6 0 1 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9" />
          <path d="M10.3 21a2 2 0 0 0 3.4 0" />
        </>
      );
    case "logOut":
      return (
        <>
          <path d="M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3" />
          <path d="M10 17l-5-5 5-5M5 12h11" />
        </>
      );
    case "logIn":
      return (
        <>
          <path d="M9 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h3" />
          <path d="m14 17 5-5-5-5M19 12H8" />
        </>
      );
    case "trash":
      return (
        <>
          <path d="M4 7h16M9 7V4.5A1.5 1.5 0 0 1 10.5 3h3A1.5 1.5 0 0 1 15 4.5V7" />
          <path d="M6.5 7 7.3 19a2 2 0 0 0 2 1.9h5.4a2 2 0 0 0 2-1.9L17.5 7" />
        </>
      );
    case "sparkles":
      return (
        <>
          <path d="M12 4 13.8 9.2 19 11l-5.2 1.8L12 18l-1.8-5.2L5 11l5.2-1.8L12 4Z" />
        </>
      );
    case "lightbulb":
      return (
        <>
          <path d="M9 18h6M10 21h4" />
          <path d="M12 3a6 6 0 0 0-4 10.5c.7.7 1 1.4 1 2.2V16h6v-.3c0-.8.3-1.5 1-2.2A6 6 0 0 0 12 3Z" />
        </>
      );
    case "externalLink":
      return (
        <>
          <path d="M14 4h6v6M20 4l-9 9" />
          <path d="M18 13v5a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h5" />
        </>
      );
  }
}
