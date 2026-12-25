export type ThemePreference = "light" | "dark";

export const THEME_STORAGE_KEY = "qanalysis.theme.v1";

export function resolveInitialTheme(
  stored: string | null | undefined,
  prefersDark: boolean,
): ThemePreference {
  if (stored === "light" || stored === "dark") {
    return stored;
  }
  return prefersDark ? "dark" : "light";
}

export function getStoredTheme(): ThemePreference | null {
  try {
    const raw = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (raw === "light" || raw === "dark") return raw;
    return null;
  } catch {
    return null;
  }
}

export function getSystemPrefersDark(): boolean {
  if (typeof window === "undefined" || !window.matchMedia) {
    return false;
  }
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

export function readCurrentTheme(): ThemePreference {
  return resolveInitialTheme(
    typeof window !== "undefined" ? getStoredTheme() : null,
    getSystemPrefersDark(),
  );
}

export function applyTheme(theme: ThemePreference): void {
  if (typeof document !== "undefined") {
    document.documentElement.classList.toggle("dark", theme === "dark");
  }
  try {
    if (typeof window !== "undefined") {
      window.localStorage.setItem(THEME_STORAGE_KEY, theme);
    }
  } catch {
    // Ignore storage quota or private browsing errors.
  }
}
