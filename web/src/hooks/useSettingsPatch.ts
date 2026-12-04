import { useCallback } from "react";

import { patch } from "@/api/client";
import { useStation } from "@/store";

/** A function that patches `/settings` with the given keys, then reloads the stored settings. */
export function useSettingsPatch(): (changes: Record<string, unknown>) => Promise<void> {
  const { reloadSettings } = useStation();
  return useCallback(
    async (changes) => {
      await patch("/settings", changes);
      await reloadSettings();
    },
    [reloadSettings],
  );
}
