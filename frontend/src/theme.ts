// Beige (default) and dark themes. The choice is kept in localStorage; index.html applies it before first paint.
import { useEffect, useState } from "react";

export type Theme = "beige" | "dark";
const KEY = "tender-theme";

function stored(): Theme {
  try {
    return localStorage.getItem(KEY) === "dark" ? "dark" : "beige";
  } catch {
    return "beige";
  }
}

export function useTheme(): [Theme, (t: Theme) => void] {
  const [theme, setTheme] = useState<Theme>(stored);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem(KEY, theme);
    } catch {
      /* private mode: the theme still applies for this visit */
    }
  }, [theme]);
  return [theme, setTheme];
}
