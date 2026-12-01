import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import App from "./App";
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
      <BrowserRouter>
        <WhoProvider initialWho={initialWho}>
          <App />
        </WhoProvider>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
