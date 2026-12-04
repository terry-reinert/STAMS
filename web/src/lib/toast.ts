import { toast } from "sonner";

import { ApiError } from "@/api/client";

export function reportError(err: unknown): void {
  toast.error(err instanceof ApiError ? err.message : String(err));
}
