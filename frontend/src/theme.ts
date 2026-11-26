import { createTheme } from "@mui/material/styles";

export const theme = createTheme({
  cssVariables: { colorSchemeSelector: "media" },
  colorSchemes: { light: true, dark: true },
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
});
