import CssBaseline from "@mui/material/CssBaseline";
import GlobalStyles from "@mui/material/GlobalStyles";
import { ThemeProvider } from "@mui/material/styles";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import App from "./App";
import { NotifyProvider } from "./components/notify";
import { migrateDatasetFavorites } from "./datasetFavorites";
import { theme } from "./theme";
import { storedWho, WhoProvider } from "./who";

const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 2000, retry: 1 } },
});

const initialWho = storedWho();
migrateDatasetFavorites(initialWho);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ThemeProvider theme={theme}>
      <CssBaseline />
      {/* Set on <body> while a config check is waiting for the server */}
      <GlobalStyles
        styles={{ "body.pal-busy, body.pal-busy *": { cursor: "progress !important" } }}
      />
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          <WhoProvider initialWho={initialWho}>
            <NotifyProvider>
              <App />
            </NotifyProvider>
          </WhoProvider>
        </BrowserRouter>
      </QueryClientProvider>
    </ThemeProvider>
  </StrictMode>,
);
