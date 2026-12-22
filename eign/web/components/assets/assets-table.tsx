"use client";

import {
  createColumnHelper,
  flexRender,
  getCoreRowModel,
  useReactTable,
  type SortingState,
} from "@tanstack/react-table";
import { useEffect, useMemo, useState } from "react";

import type { Asset, AssetClassInfo, AssetSortField } from "@/lib/types";
import { formatMoney, formatQuantity } from "@/lib/format";
import { METAL_CLASS, metalFormLabel } from "@/lib/metal";
import type { PageSize, SortDirection } from "@/lib/pagination";
import { useTableQuery } from "@/lib/use-table-query";

import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/field";
import { PaginationControls } from "@/components/ui/pagination";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeaderCell,
  TableRow,
} from "@/components/ui/table";

const columnHelper = createColumnHelper<Asset>();

export function AssetsTable({
  assets,
  total,
  classes,
  lockedAssetIds,
  page,
  pageSize,
  sizeFromUrl,
  search,
  classId,
  showZero,
  sortBy,
  sortDir,
  onEdit,
  onDelete,
}: {
  assets: Asset[];
  total: number;
  classes: readonly AssetClassInfo[];
  lockedAssetIds: ReadonlySet<number>;
  page: number;
  pageSize: PageSize;
  sizeFromUrl: boolean;
  search: string;
  classId: string;
  showZero: boolean;
  sortBy: AssetSortField;
  sortDir: SortDirection;
  onEdit: (asset: Asset) => void;
  onDelete: (asset: Asset) => void;
}) {
  const replaceQuery = useTableQuery();
  const [searchInput, setSearchInput] = useState(search);

  useEffect(() => {
    setSearchInput(search);
  }, [search]);

  useEffect(() => {
    if (searchInput === search) return;
    const timer = window.setTimeout(() => {
      replaceQuery({ search: searchInput.trim() || null, page: null });
    }, 300);
    return () => window.clearTimeout(timer);
  }, [replaceQuery, search, searchInput]);

  const sorting: SortingState = useMemo(
    () => [{ id: sortBy, desc: sortDir === "desc" }],
    [sortBy, sortDir],
  );

  const columns = useMemo(
    () => [
      columnHelper.accessor("name", {
        header: "Position",
        cell: (info) => {
          const asset = info.row.original;
          const meta =
            asset.assetClassCode === METAL_CLASS
              ? [
                  asset.metalCode,
                  metalFormLabel(asset.metalForm),
                  asset.coinWeight != null ? `${formatQuantity(asset.coinWeight)} g` : null,
                  asset.ticker,
                ]
                  .filter(Boolean)
                  .join(" · ")
              : [asset.ticker, asset.isin].filter(Boolean).join(" · ");
          return (
            <div>
              <div className="font-medium">{asset.name}</div>
              {meta ? <div className="text-xs text-muted-foreground">{meta}</div> : null}
            </div>
          );
        },
      }),
      columnHelper.accessor("assetClassCode", {
        header: "Class",
        cell: (info) => (
          <span className="rounded-full bg-muted px-2 py-0.5 text-xs font-medium text-muted-foreground">
            {info.getValue()}
          </span>
        ),
      }),
      columnHelper.accessor("quantity", {
        header: "Quantity",
        cell: (info) => `${formatQuantity(info.getValue())} ${info.row.original.unit}`,
        meta: { align: "right" },
      }),
      columnHelper.accessor("avgPurchasePrice", {
        header: "Avg price",
        cell: (info) =>
          formatMoney(info.getValue() ?? null, info.row.original.currency),
        meta: { align: "right" },
        enableSorting: false,
      }),
      columnHelper.accessor("currentPrice", {
        header: "Current price",
        cell: (info) =>
          formatMoney(info.getValue() ?? null, info.row.original.currency),
        meta: { align: "right" },
        enableSorting: false,
      }),
      columnHelper.accessor("custodian", {
        header: "Custodian",
        cell: (info) => info.getValue() ?? "—",
        enableSorting: false,
      }),
      columnHelper.display({
        id: "actions",
        header: "",
        cell: (info) => {
          const asset = info.row.original;
          return (
            <div className="flex justify-end gap-1">
              <Button size="sm" onClick={() => onEdit(asset)}>
                Edit
              </Button>
              <Button size="sm" variant="danger" onClick={() => onDelete(asset)}>
                Delete
              </Button>
            </div>
          );
        },
      }),
    ],
    [onEdit, onDelete],
  );

  const table = useReactTable({
    // The array is rendered as-is: TanStack memoises the row model by identity.
    data: assets,
    columns,
    state: { sorting },
    manualSorting: true,
    enableSortingRemoval: false,
    onSortingChange: (updater) => {
      const next = typeof updater === "function" ? updater(sorting) : updater;
      const first = next[0];
      if (!first) return;
      replaceQuery({
        sort: first.id,
        dir: first.desc ? "desc" : "asc",
        page: null,
      });
    },
    getCoreRowModel: getCoreRowModel(),
    autoResetPageIndex: false,
  });

  const hasFilters = search.length > 0 || classId.length > 0;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <label className="flex-1 basis-56 space-y-1">
          <span className="block text-xs font-medium text-muted-foreground">Search</span>
          <Input
            value={searchInput}
            onChange={(event) => setSearchInput(event.target.value)}
            placeholder="Name, ticker, ISIN, custodian…"
          />
        </label>
        <label className="space-y-1">
          <span className="block text-xs font-medium text-muted-foreground">Class</span>
          <Select
            value={classId}
            onChange={(event) =>
              replaceQuery({ classId: event.target.value || null, page: null })
            }
          >
            <option value="">All classes</option>
            {classes.map((item) => (
              <option key={item.id} value={item.id}>
                {item.code}
              </option>
            ))}
          </Select>
        </label>
        <label className="flex cursor-pointer items-center gap-2 pb-1.5 text-sm text-muted-foreground">
          <input
            type="checkbox"
            checked={showZero}
            onChange={(event) =>
              replaceQuery({ showZero: event.target.checked ? "1" : null, page: null })
            }
            className="h-4 w-4 cursor-pointer rounded border-border accent-primary"
          />
          <span>Show zero-size positions</span>
        </label>
      </div>

      {table.getRowModel().rows.length === 0 ? (
        <p className="rounded-lg border border-border bg-card px-4 py-6 text-sm text-muted-foreground">
          {total === 0
            ? hasFilters
              ? "Nothing matches the current filters."
              : "No positions yet. Create the first one to start tracking the portfolio."
            : "No positions on this page."}
        </p>
      ) : (
        <Table>
          <TableHead>
            {table.getHeaderGroups().map((headerGroup) => (
              <TableRow key={headerGroup.id}>
                {headerGroup.headers.map((header) => {
                  const sorted = header.column.getIsSorted();
                  const align = header.column.columnDef.meta?.align === "right";
                  return (
                    <TableHeaderCell
                      key={header.id}
                      className={align ? "text-right" : undefined}
                      aria-sort={
                        sorted === "asc" ? "ascending" : sorted === "desc" ? "descending" : undefined
                      }
                    >
                      {header.isPlaceholder ? null : header.column.getCanSort() ? (
                        <button
                          type="button"
                          onClick={header.column.getToggleSortingHandler()}
                          className="inline-flex items-center gap-1 uppercase hover:text-foreground"
                        >
                          {flexRender(header.column.columnDef.header, header.getContext())}
                          <span aria-hidden>{sorted === "asc" ? "▲" : sorted === "desc" ? "▼" : ""}</span>
                        </button>
                      ) : (
                        flexRender(header.column.columnDef.header, header.getContext())
                      )}
                    </TableHeaderCell>
                  );
                })}
              </TableRow>
            ))}
          </TableHead>
          <TableBody>
            {table.getRowModel().rows.map((row) => (
              <TableRow key={row.id}>
                {row.getVisibleCells().map((cell) => (
                  <TableCell
                    key={cell.id}
                    className={cell.column.columnDef.meta?.align === "right" ? "text-right" : undefined}
                  >
                    {flexRender(cell.column.columnDef.cell, cell.getContext())}
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}

      {lockedAssetIds.size > 0 ? (
        <p className="text-xs text-muted-foreground">
          Quantity and average price are derived from trades for positions that already have them.
        </p>
      ) : null}

      <PaginationControls
        page={page}
        pageSize={pageSize}
        total={total}
        storageKey="eign.positions.pageSize"
        sizeFromUrl={sizeFromUrl}
      />
    </div>
  );
}
