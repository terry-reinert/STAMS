import { DeviceTable } from "@/components/station/DeviceTable";
import { ManualControl } from "@/components/station/ManualControl";
import { RolesEditor } from "@/components/station/RolesEditor";

export function Station() {
  return (
    <div className="flex flex-col gap-4 p-4">
      <DeviceTable />
      <div className="grid gap-4 md:grid-cols-2">
        <RolesEditor />
        <ManualControl />
      </div>
    </div>
  );
}
