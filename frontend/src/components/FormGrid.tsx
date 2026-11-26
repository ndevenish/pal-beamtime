import Box from "@mui/material/Box";
import type { FormEvent, ReactNode } from "react";

/** A two-column label/field form, submitted with Enter or its Check button. */
export function FormGrid({ children, onSubmit }: { children: ReactNode; onSubmit: () => void }) {
  return (
    <Box
      component="form"
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        onSubmit();
      }}
      sx={{ display: "flex", flexDirection: "column", gap: 1.5, maxWidth: 720, pt: 1 }}
    >
      {children}
    </Box>
  );
}
