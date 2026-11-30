const LEGACY_KEY = "pal.datasets.favorites";

function favoritesKey(who: string): string {
  return `${LEGACY_KEY}:${who}`;
}

/** Assign the old browser-wide list to the name saved before this page loaded. */
export function migrateDatasetFavorites(who: string) {
  try {
    const legacy = localStorage.getItem(LEGACY_KEY);
    if (legacy === null) return;
    const key = favoritesKey(who);
    if (localStorage.getItem(key) === null) localStorage.setItem(key, legacy);
    localStorage.removeItem(LEGACY_KEY);
  } catch {
    // Storage may be unavailable.
  }
}

export function storedFavorites(who: string): Set<string> {
  try {
    const names: unknown = JSON.parse(localStorage.getItem(favoritesKey(who)) ?? "[]");
    if (Array.isArray(names)) {
      return new Set(names.filter((name): name is string => typeof name === "string"));
    }
  } catch {
    // The star still works when browser storage is unavailable.
  }
  return new Set();
}

export function saveFavorites(who: string, favorites: Set<string>) {
  try {
    localStorage.setItem(favoritesKey(who), JSON.stringify([...favorites]));
  } catch {
    // Favorites still work for this page when browser storage is unavailable.
  }
}
