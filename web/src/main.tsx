import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import App from "@/App";
import "@/index.css";

const root = document.querySelector("#root");
if (root === null) {
  throw new Error("index.html has no #root element to mount the app on");
}

createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
