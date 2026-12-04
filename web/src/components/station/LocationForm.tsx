import { useState } from "react";

import { ApiError } from "@/api/client";
import type { Location } from "@/api/types";
import { TextField } from "@/components/station/TextField";
import { Button } from "@/components/ui/button";
import { useSettingsPatch } from "@/hooks/useSettingsPatch";
import { fieldErrorsByPath } from "@/lib/schema";
import { reportError } from "@/lib/toast";
import { useStation } from "@/store";

interface Draft {
  name: string;
  latitude: string;
  longitude: string;
  elevation: string;
}

function draftOf(location: Location | null): Draft {
  return {
    name: location?.name ?? "",
    latitude: location === null ? "" : String(location.latitude),
    longitude: location === null ? "" : String(location.longitude),
    elevation: location === null ? "" : String(location.elevation_m),
  };
}

function complete(draft: Draft): boolean {
  return [draft.latitude, draft.longitude, draft.elevation].every((text) => text.trim() !== "");
}

const NOT_A_NUMBER = "must be a number";

/** An error for each numeric field whose text is not a finite number, keyed as the API names it. */
function numberErrors(draft: Draft): Record<string, string> {
  const errors: Record<string, string> = {};
  if (!Number.isFinite(Number(draft.latitude))) {
    errors["latitude"] = NOT_A_NUMBER;
  }
  if (!Number.isFinite(Number(draft.longitude))) {
    errors["longitude"] = NOT_A_NUMBER;
  }
  if (!Number.isFinite(Number(draft.elevation))) {
    errors["elevation_m"] = NOT_A_NUMBER;
  }
  return errors;
}

function LocationFields({ location }: { location: Location | null }) {
  const patchSettings = useSettingsPatch();
  const [draft, setDraft] = useState(() => draftOf(location));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const field = (key: keyof Draft) => (value: string) => setDraft({ ...draft, [key]: value });

  const save = async () => {
    const invalid = numberErrors(draft);
    setErrors(invalid);
    if (Object.keys(invalid).length > 0) {
      return;
    }
    setBusy(true);
    try {
      await patchSettings({
        location: {
          name: draft.name.trim(),
          latitude: Number(draft.latitude),
          longitude: Number(draft.longitude),
          elevation_m: Number(draft.elevation),
        },
      });
    } catch (err) {
      const placed = err instanceof ApiError ? fieldErrorsByPath(err, "location") : {};
      if (Object.keys(placed).length > 0) {
        setErrors(placed);
      } else {
        reportError(err);
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <TextField
        id="location-name"
        label="Name"
        value={draft.name}
        error={errors["name"]}
        onChange={field("name")}
      />
      <TextField
        id="location-latitude"
        numeric
        label="Latitude"
        value={draft.latitude}
        error={errors["latitude"]}
        onChange={field("latitude")}
      />
      <TextField
        id="location-longitude"
        numeric
        label="Longitude"
        value={draft.longitude}
        error={errors["longitude"]}
        onChange={field("longitude")}
      />
      <TextField
        id="location-elevation"
        numeric
        label="Elevation (m)"
        value={draft.elevation}
        error={errors["elevation_m"]}
        onChange={field("elevation")}
      />
      <Button className="self-start" disabled={busy || !complete(draft)} onClick={save}>
        Save
      </Button>
    </>
  );
}

/** The ground station's location; a 422 places its messages under the fields it names. */
export function LocationForm() {
  const { settings } = useStation();
  const location = settings?.location ?? null;
  return (
    <section className="flex flex-col gap-3 border border-border bg-panel p-3">
      <h2 className="label">Location</h2>
      {settings !== null && <LocationFields key={JSON.stringify(location)} location={location} />}
    </section>
  );
}
