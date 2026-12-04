import { EventLog } from "@/components/log/EventLog";
import { HistoryTable } from "@/components/log/HistoryTable";

export function Log() {
  return (
    <div className="flex flex-col gap-4 p-4">
      <HistoryTable />
      <EventLog />
    </div>
  );
}
