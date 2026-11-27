import Box from "@mui/material/Box";
import type { SxProps, Theme } from "@mui/material/styles";
import type { AnsiSpan, AnsiStyle } from "./ansiParse";

// Theme colours, so they read in light and dark mode alike
const COLOURS = [
  "text.primary", // black: the text colour, which shows on either background
  "error.main",
  "success.main",
  "warning.main",
  "info.main",
  "secondary.main",
  "#00acc1", // cyan
  "text.secondary", // white
];

function sx(style: AnsiStyle): SxProps<Theme> {
  return {
    color: style.fg !== undefined ? COLOURS[style.fg] : undefined,
    bgcolor: style.bg !== undefined ? COLOURS[style.bg] : undefined,
    fontWeight: style.bold ? "bold" : undefined,
    opacity: style.dim ? 0.7 : undefined,
    fontStyle: style.italic ? "italic" : undefined,
    textDecoration: style.underline ? "underline" : undefined,
  };
}

/** Styled runs of text, as parseAnsi splits them. */
export function AnsiSpans({ spans }: { spans: AnsiSpan[] }) {
  return spans.map((s, i) =>
    Object.keys(s.style).length === 0 ? (
      s.text
    ) : (
      <Box component="span" key={i} sx={sx(s.style)}>
        {s.text}
      </Box>
    ),
  );
}
