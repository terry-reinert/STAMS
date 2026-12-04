import { BrowserRouter, Route, Routes } from "react-router";

import { CommandPalette } from "@/components/CommandPalette";
import { Header } from "@/components/Header";
import { Toaster } from "@/components/ui/sonner";
import type { connectEvents } from "@/lib/ws";
import { Dashboard } from "@/pages/Dashboard";
import { Log } from "@/pages/Log";
import { NotFound } from "@/pages/NotFound";
import { Satellites } from "@/pages/Satellites";
import { Station } from "@/pages/Station";
import { StationProvider } from "@/store";

interface AppProps {
  connect?: typeof connectEvents;
}

export default function App({ connect }: AppProps) {
  return (
    <BrowserRouter>
      <StationProvider {...(connect === undefined ? {} : { connect })}>
        <Toaster />
        <CommandPalette />
        <Header />
        <main className="p-4">
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/station" element={<Station />} />
            <Route path="/satellites" element={<Satellites />} />
            <Route path="/log" element={<Log />} />
            <Route path="*" element={<NotFound />} />
          </Routes>
        </main>
      </StationProvider>
    </BrowserRouter>
  );
}
