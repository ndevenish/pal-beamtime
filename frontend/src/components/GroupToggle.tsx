import IconButton from "@mui/material/IconButton";
import ChevronRightIcon from "@mui/icons-material/ChevronRight";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import { useState } from "react";

/** Which run groups (by first run) are open: all start closed. */
// eslint-disable-next-line react-refresh/only-export-components
export function useOpenGroups() {
  const [open, setOpen] = useState<Set<number>>(new Set());
  const toggle = (first: number) =>
    setOpen((o) => {
      const next = new Set(o);
      if (next.has(first)) next.delete(first);
      else next.add(first);
      return next;
    });
  return { isOpen: (first: number) => open.has(first), toggle };
}

/** The show/hide button of a group's row. */
export function GroupToggle({ open, onClick }: { open: boolean; onClick: () => void }) {
  return (
    <IconButton size="small" aria-label={open ? "Hide runs" : "Show runs"} onClick={onClick}>
      {open ? <ExpandMoreIcon fontSize="small" /> : <ChevronRightIcon fontSize="small" />}
    </IconButton>
  );
}
