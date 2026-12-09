import RemoveIcon from "@mui/icons-material/RemoveCircleOutlined";
import Autocomplete, { createFilterOptions } from "@mui/material/Autocomplete";
import Box from "@mui/material/Box";
import Chip from "@mui/material/Chip";
import TextField from "@mui/material/TextField";
import type { SxProps, Theme } from "@mui/material/styles";
import { useState } from "react";
import { bare, isRemoval, splitList } from "../format";

/**
 * Add `extra` to `tags`, keeping order. A tag replaces an existing pill for
 * the same name, so adding "-x" over "x" (or the reverse) flips it.
 */
function merge(tags: string[], extra: string[], allowRemove: boolean): string[] {
  const key = allowRemove ? bare : (t: string) => t;
  let out = [...tags];
  for (const t of extra) {
    if (allowRemove && !bare(t)) continue;
    out = [...out.filter((o) => key(o) !== key(t)), t];
  }
  return out;
}

const filterOptions = createFilterOptions<string>({ matchFrom: "start" });

/**
 * Tags as deletable pills. Enter or a comma turns the typed text into a pill,
 * as does leaving the field, so a half-typed tag isn't lost on submit.
 * Enter on an empty entry submits the surrounding form as usual.
 *
 * With `allowRemove`, "-name" makes a red pill meaning "remove this tag".
 */
export function TagsInput({
  value,
  onChange,
  options = [],
  allowRemove = false,
  label = "Tags",
  placeholder,
  helperText,
  disabled,
  sx,
}: {
  value: string[];
  onChange: (tags: string[]) => void;
  options?: string[];
  allowRemove?: boolean;
  label?: string;
  placeholder?: string;
  helperText?: string;
  disabled?: boolean;
  sx?: SxProps<Theme>;
}) {
  const [input, setInput] = useState("");
  const commit = (text: string) => {
    const extra = splitList(text);
    if (extra.length) onChange(merge(value, extra, allowRemove));
    setInput("");
  };
  return (
    <Autocomplete
      multiple
      freeSolo
      size="small"
      disabled={disabled}
      options={(allowRemove ? [...options, ...options.map((o) => `-${o}`)] : options).filter(
        (o) => !value.includes(o),
      )}
      filterOptions={filterOptions}
      value={value}
      onChange={(_, tags) => onChange(merge([], tags.flatMap(splitList), allowRemove))}
      inputValue={input}
      onInputChange={(_, text, reason) => {
        if (reason === "input" && text.includes(",")) commit(text);
        else setInput(text);
      }}
      onBlur={() => commit(input)}
      renderValue={(tags, getItemProps) =>
        tags.map((tag, index) => {
          const { key, ...props } = getItemProps({ index });
          return allowRemove && isRemoval(tag) ? (
            <Chip
              key={key}
              label={bare(tag)}
              title={`Remove tag ${bare(tag)}`}
              icon={<RemoveIcon />}
              color="error"
              size="small"
              {...props}
            />
          ) : (
            <Chip key={key} label={tag} size="small" {...props} />
          );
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
export function TagChips({
  tags,
  empty = "—",
  wrap = true,
}: {
  tags: string[];
  empty?: string;
  /** false keeps the pills on one line, e.g. in a table cell that widens instead */
  wrap?: boolean;
}) {
  if (!tags.length) return <>{empty}</>;
  return (
    <Box
      component="span"
      sx={{
        display: "inline-flex",
        gap: 0.5,
        flexWrap: wrap ? "wrap" : "nowrap",
        verticalAlign: "middle",
      }}
    >
      {tags.map((t) => (
        <Chip key={t} label={t} size="small" variant="outlined" />
      ))}
    </Box>
  );
}
