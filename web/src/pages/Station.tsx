import { DecodersTable } from "@/components/station/DecodersTable";
import { DeviceTable } from "@/components/station/DeviceTable";
import { LocationForm } from "@/components/station/LocationForm";
import { ManualControl } from "@/components/station/ManualControl";
import { PolicyForm } from "@/components/station/PolicyForm";
import { RolesEditor } from "@/components/station/RolesEditor";
import { ServerForm } from "@/components/station/ServerForm";
import { SourcesTable } from "@/components/station/SourcesTable";

export function Station() {
  return (
    <div className="flex flex-col gap-4 p-4">
      <DeviceTable />
      <div className="grid gap-4 md:grid-cols-2">
        <RolesEditor />
        <ManualControl />
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        <LocationForm />
        <SourcesTable />
      </div>
      <DecodersTable />
      <div className="grid gap-4 md:grid-cols-2">
        <PolicyForm />
        <ServerForm />
      </div>
    </div>
  );
}
