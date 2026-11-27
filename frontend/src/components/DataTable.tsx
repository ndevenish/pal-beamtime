import Box from "@mui/material/Box";
import Checkbox from "@mui/material/Checkbox";
import LinearProgress from "@mui/material/LinearProgress";
import Paper from "@mui/material/Paper";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableContainer from "@mui/material/TableContainer";
import TableHead from "@mui/material/TableHead";
import TablePagination from "@mui/material/TablePagination";
import TableRow from "@mui/material/TableRow";
import TableSortLabel from "@mui/material/TableSortLabel";
import type { SxProps, Theme } from "@mui/material/styles";
import { useMemo, useRef, useState, type ReactNode } from "react";
import { Muted } from "./common";

/**
 * A sortable table, in place of MUI's free DataGrid, which can't show more
 * than 100 rows on a page.
 */

export interface Column<R> {
  field: string;
  headerName: string;
  /** Fixed width in px; without one the column takes the spare width. */
  width?: number;
  minWidth?: number;
  type?: "number";
  align?: "left" | "right";
  /** Default true. */
  sortable?: boolean;
  /** What the column sorts by and shows by default; `row[field]` if not given. */
  value?: (row: R) => unknown;
  render?: (row: R) => ReactNode;
  /** Stuck to the right edge when the table scrolls sideways. */
  stickyRight?: boolean;
}

export interface Sort {
  field: string;
  direction: "asc" | "desc";
}

export type Checked = boolean | "some";

export interface Selection<R> {
  checked: (row: R) => Checked;
  onToggle: (row: R) => void;
  /**
   * Shift-click: tick (or untick) every row shown from the last one clicked
   * to this one, as the clicked row is going. Without it shift-click toggles.
   */
  onSetMany?: (rows: R[], checked: boolean) => void;
  /** Whether the shown rows are all, some or none selected. */
  all: Checked;
  onToggleAll: () => void;
}

function cellValue<R>(column: Column<R>, row: R): unknown {
  return column.value ? column.value(row) : (row as Record<string, unknown>)[column.field];
}

function empty(v: unknown) {
  return v === null || v === undefined || v === "";
}

/** Blanks last in either direction. */
function compare(a: unknown, b: unknown, direction: Sort["direction"]): number {
  if (empty(a) || empty(b)) return Number(empty(a)) - Number(empty(b));
  const sign = direction === "asc" ? 1 : -1;
  if (typeof a === "number" && typeof b === "number") return sign * (a - b);
  return sign * String(a).localeCompare(String(b), undefined, { numeric: true });
}

export function DataTable<R>({
  rows,
  columns,
  getRowId,
  sort: sortProp,
  onSortChange,
  pageSize,
  selection,
  loading,
  noRows = "No rows.",
  rowSx,
}: {
  rows: R[];
  columns: Column<R>[];
  getRowId: (row: R) => string | number;
  /** Controlled sort; uncontrolled if not given. */
  sort?: Sort | null;
  onSortChange?: (sort: Sort | null) => void;
  /** Rows per page; every row on one page if not given. */
  pageSize?: number;
  selection?: Selection<R>;
  loading?: boolean;
  noRows?: ReactNode;
  rowSx?: (row: R) => SxProps<Theme> | undefined;
}) {
  const [ownSort, setOwnSort] = useState<Sort | null>(null);
  const sort = sortProp !== undefined ? sortProp : ownSort;
  const setSort = (s: Sort | null) => {
    setOwnSort(s);
    onSortChange?.(s);
  };
  const [page, setPage] = useState(0);
  // The last row ticked or unticked, and whether shift was held for this click
  const anchor = useRef<string | number | null>(null);
  const shift = useRef(false);
  const [perPage, setPerPage] = useState(pageSize ?? 0);

  const sorted = useMemo(() => {
    const column = sort && columns.find((c) => c.field === sort.field);
    if (!sort || !column) return rows;
    return rows
      .map((row, i) => ({ row, i, v: cellValue(column, row) }))
      .sort((a, b) => compare(a.v, b.v, sort.direction) || a.i - b.i)
      .map((x) => x.row);
  }, [rows, columns, sort]);
  const pages = perPage ? Math.max(1, Math.ceil(sorted.length / perPage)) : 1;
  const current = Math.min(page, pages - 1);
  const visible = perPage ? sorted.slice(current * perPage, (current + 1) * perPage) : sorted;

  // Click a header: ascending, then descending, then back to the default order
  const cycle = (field: string) =>
    setSort(
      sort?.field !== field
        ? { field, direction: "asc" }
        : sort.direction === "asc"
          ? { field, direction: "desc" }
          : null,
    );
  const right = (c: Column<R>) => (c.align ?? (c.type === "number" ? "right" : "left")) === "right";
  const stickySx = {
    position: "sticky",
    right: 0,
    zIndex: 1,
    bgcolor: "background.paper",
    borderLeft: 1,
    borderLeftColor: "divider",
  } as const;
  const width = (c: Column<R>) =>
    c.width ? { width: c.width, maxWidth: c.width } : { minWidth: c.minWidth ?? 120 };

  return (
    <Paper variant="outlined">
      <TableContainer>
        {loading && <LinearProgress />}
        <Table
          size="small"
          sx={{
            "& td, & th": {
              whiteSpace: "nowrap",
              overflow: "hidden",
              textOverflow: "ellipsis",
              py: 0.5,
            },
          }}
        >
          <TableHead>
            <TableRow>
              {selection && (
                <TableCell padding="checkbox">
                  <Checkbox
                    size="small"
                    checked={selection.all === true}
                    indeterminate={selection.all === "some"}
                    onChange={selection.onToggleAll}
                    slotProps={{ input: { "aria-label": "Select every row shown" } }}
                  />
                </TableCell>
              )}
              {columns.map((c) => (
                <TableCell
                  key={c.field}
                  align={right(c) ? "right" : "left"}
                  sx={{ ...width(c), fontWeight: 500, ...(c.stickyRight ? stickySx : {}) }}
                  sortDirection={sort?.field === c.field ? sort.direction : false}
                >
                  {c.sortable === false || !c.headerName ? (
                    c.headerName
                  ) : (
                    <TableSortLabel
                      active={sort?.field === c.field}
                      direction={sort?.field === c.field ? sort.direction : "asc"}
                      onClick={() => cycle(c.field)}
                    >
                      {c.headerName}
                    </TableSortLabel>
                  )}
                </TableCell>
              ))}
            </TableRow>
          </TableHead>
          <TableBody>
            {visible.map((row) => {
              const checked = selection?.checked(row) ?? false;
              return (
                <TableRow key={getRowId(row)} hover selected={checked === true} sx={rowSx?.(row)}>
                  {selection && (
                    <TableCell
                      padding="checkbox"
                      // Shift-click selects rows, not the text between them
                      onMouseDown={(e) => e.shiftKey && e.preventDefault()}
                    >
                      <Checkbox
                        size="small"
                        checked={checked === true}
                        indeterminate={checked === "some"}
                        onClick={(e) => (shift.current = e.shiftKey)}
                        onChange={() => {
                          const id = getRowId(row);
                          const from = visible.findIndex((r) => getRowId(r) === anchor.current);
                          const to = visible.indexOf(row);
                          anchor.current = id;
                          if (shift.current && selection.onSetMany && from >= 0) {
                            const [lo, hi] = from < to ? [from, to] : [to, from];
                            selection.onSetMany(visible.slice(lo, hi + 1), checked !== true);
                          } else {
                            selection.onToggle(row);
                          }
                        }}
                        slotProps={{ input: { "aria-label": "Select row" } }}
                      />
                    </TableCell>
                  )}
                  {columns.map((c) => (
                    <TableCell
                      key={c.field}
                      align={right(c) ? "right" : "left"}
                      sx={{ ...width(c), ...(c.stickyRight ? stickySx : {}) }}
                    >
                      {c.render ? c.render(row) : String(cellValue(c, row) ?? "")}
                    </TableCell>
                  ))}
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </TableContainer>
      {!loading && !rows.length && (
        <Box sx={{ p: 2, textAlign: "center" }}>
          <Muted>{noRows}</Muted>
        </Box>
      )}
      {pageSize !== undefined && sorted.length > pageSize && (
        <TablePagination
          component="div"
          count={sorted.length}
          page={current}
          onPageChange={(_, p) => setPage(p)}
          rowsPerPage={perPage}
          onRowsPerPageChange={(e) => {
            setPerPage(Number(e.target.value));
            setPage(0);
          }}
          rowsPerPageOptions={[...new Set([pageSize, 300, 1000])].sort((a, b) => a - b)}
        />
      )}
    </Paper>
  );
}
