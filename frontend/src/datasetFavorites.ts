import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { call, client } from "./api/client";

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

function storedFavorites(who: string): Set<string> {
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

function saveFavorites(who: string, favorites: Set<string>) {
  try {
    localStorage.setItem(favoritesKey(who), JSON.stringify([...favorites]));
  } catch {
    // Favorites still work for this page when browser storage is unavailable.
  }
}

const favoritesQuery = (who: string) => ["dataset-favorites", who] as const;

export function useDatasetFavorites(who: string) {
  const queryClient = useQueryClient();
  const [anonymous, setAnonymous] = useState(() => storedFavorites(""));
  const query = useQuery({
    queryKey: favoritesQuery(who),
    enabled: Boolean(who),
    queryFn: async () => {
      const imported = [...storedFavorites(who)];
      if (imported.length) {
        const result = await call(
          client.PUT("/api/datasets/favorites", { body: { who, imported } }),
        );
        // Keep the local list until the server acknowledges the import.
        try {
          localStorage.removeItem(favoritesKey(who));
        } catch {
          // Repeating the import is safe if storage is unavailable.
        }
        return result;
      }
      return call(client.GET("/api/datasets/favorites", { params: { query: { who } } }));
    },
  });
  const update = useMutation({
    mutationFn: ({ who, name, favorite }: { who: string; name: string; favorite: boolean }) =>
      call(
        client.PUT("/api/datasets/favorites", {
          body: { who, changes: { [name]: favorite } },
        }),
      ),
    onSuccess: (_, { who }) =>
      queryClient.invalidateQueries({ queryKey: favoritesQuery(who), exact: true }),
  });
  const favorites = who ? new Set(query.data?.names) : anonymous;
  const saving = update.isPending && update.variables.who === who;
  const canToggle = !who || (query.isSuccess && !saving);
  return {
    favorites,
    canToggle,
    error: query.error ?? (update.variables?.who === who ? update.error : null),
    toggle: (name: string) => {
      if (!canToggle) return;
      const favorite = !favorites.has(name);
      if (who) {
        update.mutate({ who, name, favorite });
      } else {
        const next = new Set(anonymous);
        if (favorite) next.add(name);
        else next.delete(name);
        setAnonymous(next);
        saveFavorites("", next);
      }
    },
  };
}
