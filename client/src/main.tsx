import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";

import "../design/eko-factory.css";
import "./app.css";

import { ApiError } from "./api/client";
import { App } from "./App";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // Responses are Cache-Control: no-store, so nothing may outlive the session.
      gcTime: 5 * 60_000,
      refetchOnWindowFocus: true,
      refetchIntervalInBackground: false,
      retry: (failureCount, error) => {
        // A 4xx is a final answer — retrying a 403 gate_closed or a 409 conflict
        // only turns one clear refusal into three.
        if (error instanceof ApiError && error.status >= 400 && error.status < 500) return false;
        return failureCount < 2;
      },
    },
  },
});

// Vite injects the real `base` from vite.config.ts as `import.meta.env.BASE_URL` -- "/" in dev,
// "/redhat-dashboard/" once built with VITE_BASE_PATH set for the rack. Without a matching
// `basename` here, the router sees the *full* pathname (including the nginx-stripped-back-in
// prefix) and matches none of its routes, rendering "No such screen" for every URL in production
// even though every asset loaded correctly. `basename` takes no trailing slash.
const basename = import.meta.env.BASE_URL.replace(/\/$/, "") || "/";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      {/* Opted in early so the console stays clean; both are no-ops for this app. */}
      <BrowserRouter
        basename={basename}
        future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
      >
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
