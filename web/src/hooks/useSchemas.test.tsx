import { renderHook, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { afterEach, expect, it, vi } from "vitest";

import { useSchemas } from "@/hooks/useSchemas";
import { stubSnapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const drivers = { radios: { sim: {} }, rotators: { sim: {} } };
const sources = { element_sources: { celestrak: {} }, transponder_sources: {} };

it("loads the driver, source, and decoder schemas", async () => {
  const decoders = { kiss_tcp: {}, sim: {} };
  stubSnapshot({
    routes: {
      "/schema/drivers": drivers,
      "/schema/sources": sources,
      "/schema/decoders": decoders,
    },
  });
  const { result } = renderHook(() => useSchemas());
  await waitFor(() => expect(result.current).toEqual({ drivers, sources, decoders }));
});

it("keeps the driver list when the source schemas fail, reporting once", async () => {
  const error = vi.spyOn(toast, "error").mockImplementation(() => "");
  stubSnapshot({ routes: { "/schema/drivers": drivers } });
  const { result } = renderHook(() => useSchemas());
  await waitFor(() => expect(result.current.drivers).toEqual(drivers));
  await waitFor(() => expect(error).toHaveBeenCalledTimes(1));
  expect(result.current.sources).toBeUndefined();
});
