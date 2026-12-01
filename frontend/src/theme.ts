import { createTheme, type ThemeOptions } from "@mui/material/styles";

const options: ThemeOptions = {
  typography: {
    fontSize: 13,
    h1: { fontSize: "1.5rem", fontWeight: 600 },
    h2: { fontSize: "1.15rem", fontWeight: 600 },
    h3: { fontSize: "1rem", fontWeight: 600 },
  },
  components: {
    MuiTable: { defaultProps: { size: "small" } },
    MuiTextField: { defaultProps: { size: "small" } },
    MuiSelect: { defaultProps: { size: "small" } },
    MuiFormControl: { defaultProps: { size: "small" } },
    MuiButton: { defaultProps: { size: "small" } },
    MuiChip: { defaultProps: { size: "small", variant: "outlined" } },
    MuiTableCell: { styleOverrides: { root: { verticalAlign: "top" } } },
  },
};

export const theme = createTheme({
  ...options,
  cssVariables: { colorSchemeSelector: "media" },
  colorSchemes: { light: true, dark: true },
});

export const roseTheme = createTheme({
  ...options,
  palette: { background: { default: "#FFE6E9" } },
});

export function usesRoseTheme(who: string): boolean {
  const name = who.trim().toLowerCase();
  return name === "abbey" || name.startsWith("el");
}
