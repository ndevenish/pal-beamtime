import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import App from "./App";
import { visit } from "./api/client";
import { migrateDatasetFavorites } from "./datasetFavorites";
import { storedWho, WhoProvider } from "./who";

const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 2000, retry: 1 } },
});

const initialWho = storedWho();
migrateDatasetFavorites(initialWho);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      {/* A visit's pages are all under its name (api/client.ts) */}
      <BrowserRouter basename={visit ? `/${encodeURIComponent(visit)}` : undefined}>
        <WhoProvider initialWho={initialWho}>
          <App />
        </WhoProvider>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
