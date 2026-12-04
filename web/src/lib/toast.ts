import { toast } from "sonner";

import { ApiError } from "@/api/client";
import { placeFieldErrors } from "@/lib/schema";

export function reportError(err: unknown): void {
  toast.error(err instanceof ApiError ? err.message : String(err));
}

/** Toast what `keyOf` maps to no rendered field and return the messages that it does. */
export function reportUnplaced(
  err: unknown,
  keyOf: (field: string) => string | undefined,
): Record<string, string> {
  if (!(err instanceof ApiError) || err.fields.length === 0) {
    reportError(err);
    return {};
  }
  const { errors, unplaced } = placeFieldErrors(err, keyOf);
  if (unplaced.length > 0) {
    reportError(unplaced.join("; "));
  }
  return errors;
}
