import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { FlatCompat } from "@eslint/eslintrc";

const compat = new FlatCompat({ baseDirectory: dirname(fileURLToPath(import.meta.url)) });
const eslintConfig = [
  { ignores: [".next/**", "node_modules/**", "out/**", "next-env.d.ts"] },
  ...compat.extends("next/core-web-vitals", "next/typescript"),
  {
    rules: {
      "no-warning-comments": [
        "error",
        { terms: ["TODO", "FIXME", "HACK"], location: "anywhere" },
      ],
      "id-denylist": [
        "error",
        "util",
        "utils",
        "helper",
        "helpers",
        "common",
        "shared",
        "misc",
        "manager",
        "handler",
        "handlers",
      ],
      "@typescript-eslint/no-explicit-any": "error",
      "@typescript-eslint/no-non-null-assertion": "error",
    },
  },
];

export default eslintConfig;
