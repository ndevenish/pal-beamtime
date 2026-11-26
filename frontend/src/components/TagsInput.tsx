import Autocomplete from "@mui/material/Autocomplete";
import Box from "@mui/material/Box";
import Chip from "@mui/material/Chip";
import TextField from "@mui/material/TextField";
import type { SxProps, Theme } from "@mui/material/styles";
import { useState } from "react";
import { splitList } from "../format";

/** Add tags in `extra` that aren't already in `tags`, keeping order. */
function merge(tags: string[], extra: string[]): string[] {
  const out = [...tags];
  for (const t of extra) if (!out.includes(t)) out.push(t);
  return out;
}

/**
 * Tags as deletable pills. Enter or a comma turns the typed text into a pill,
 * as does leaving the field, so a half-typed tag isn't lost on submit.
 * Enter on an empty entry submits the surrounding form as usual.
 */
export function TagsInput({
  value,
  onChange,
  options = [],
  label = "Tags",
  placeholder,
  helperText,
  sx,
}: {
  value: string[];
  onChange: (tags: string[]) => void;
  options?: string[];
  label?: string;
  placeholder?: string;
  helperText?: string;
  sx?: SxProps<Theme>;
}) {
  const [input, setInput] = useState("");
  const commit = (text: string) => {
    const extra = splitList(text);
    if (extra.length) onChange(merge(value, extra));
    setInput("");
  };
  return (
    <Autocomplete
      multiple
      freeSolo
      size="small"
      options={options.filter((o) => !value.includes(o))}
      value={value}
      onChange={(_, tags) =>
        onChange(
          merge(
            [],
            tags.flatMap((t) => splitList(t)),
          ),
        )
      }
      inputValue={input}
      onInputChange={(_, text, reason) => {
        if (reason === "input" && text.includes(",")) commit(text);
        else setInput(text);
      }}
      onBlur={() => commit(input)}
      renderValue={(tags, getItemProps) =>
        tags.map((tag, index) => {
          const { key, ...props } = getItemProps({ index });
          return <Chip key={key} label={tag} size="small" {...props} />;
        })
      }
      renderInput={(params) => (
        <TextField
          {...params}
          label={label}
          placeholder={value.length ? undefined : placeholder}
          helperText={helperText}
        />
      )}
      sx={sx}
    />
  );
}

/** Read-only tags as pills, or `empty` if there are none. */
export function TagChips({ tags, empty = "—" }: { tags: string[]; empty?: string }) {
  if (!tags.length) return <>{empty}</>;
  return (
    <Box
      component="span"
      sx={{ display: "inline-flex", gap: 0.5, flexWrap: "wrap", verticalAlign: "middle" }}
    >
      {tags.map((t) => (
        <Chip key={t} label={t} size="small" variant="outlined" />
      ))}
    </Box>
  );
}
