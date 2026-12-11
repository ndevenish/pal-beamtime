import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Paper from "@mui/material/Paper";
import TextField from "@mui/material/TextField";
import Typography from "@mui/material/Typography";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ErrorAlert, Muted } from "./common";
import { useNotify } from "./notify";
import { useCanEdit } from "../api/queries";
import { useWho } from "../who";

/** A note (a dataset's, an approach's), edited in place and saved straight
 * to the config by `save`: a note changes nothing about processing, so it
 * has no preview. */
export function NoteEditor({
  note,
  save,
  helperText,
  dense = false,
}: {
  note: string;
  save: (note: string, who: string) => Promise<unknown>;
  helperText: string;
  /** Inline (in a table cell) rather than a box of its own */
  dense?: boolean;
}) {
  const [text, setText] = useState<string | null>(null);
  const { who } = useWho();
  const canEdit = useCanEdit();
  const notify = useNotify();
  const queryClient = useQueryClient();
  const mutation = useMutation({
    mutationFn: (value: string) => save(value, who),
    onSuccess: () => {
      notify("Note saved");
      setText(null);
      queryClient.invalidateQueries();
    },
  });
  if (text === null) {
    const shown = (
      <Typography
        variant={dense ? "body2" : "body1"}
        sx={{ flexGrow: 1, whiteSpace: "pre-line", fontStyle: note ? "italic" : undefined }}
      >
        {note || <Muted>No note.</Muted>}
      </Typography>
    );
    const button = canEdit && (
      <Button size="small" onClick={() => setText(note)}>
        {note ? "Edit note" : "Add a note"}
      </Button>
    );
    return dense ? (
      <Box sx={{ display: "flex", gap: 1, alignItems: "flex-start" }}>
        {shown}
        {button}
      </Box>
    ) : (
      <Paper
        variant="outlined"
        sx={{ p: 1.5, mb: 2, display: "flex", gap: 1, alignItems: "flex-start" }}
      >
        {shown}
        {button}
      </Paper>
    );
  }
  return (
    <Box
      component="form"
      sx={{ mb: dense ? 0 : 2 }}
      onSubmit={(e) => {
        e.preventDefault();
        mutation.mutate(text);
      }}
    >
      <ErrorAlert error={mutation.error} title="Not saved." />
      <TextField
        label="Note"
        multiline
        minRows={2}
        fullWidth
        autoFocus
        size={dense ? "small" : undefined}
        value={text}
        onChange={(e) => setText(e.target.value)}
        helperText={helperText}
      />
      <Box sx={{ display: "flex", gap: 1, mt: 1 }}>
        <Button
          type="submit"
          variant="contained"
          size={dense ? "small" : undefined}
          disabled={mutation.isPending}
        >
          Save
        </Button>
        <Button size={dense ? "small" : undefined} onClick={() => setText(null)}>
          Cancel
        </Button>
      </Box>
    </Box>
  );
}
