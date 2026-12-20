"use client";

import {
  createColumnHelper,
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getSortedRowModel,
  useReactTable,
  type FilterFn,
  type SortingState,
} from "@tanstack/react-table";
import { useMemo, useState } from "react";

import type {
  Asset,
  IncomePlan,
  IncomeType,
  PlanStatus,
} from "@/lib/types";
import { INCOME_TYPE_LABELS } from "@/lib/income";
import { formatMoney, formatPercent, formatQuantity } from "@/lib/format";
import { cn } from "@/lib/utils";

import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/field";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeaderCell,
  TableRow,
} from "@/components/ui/table";

const columnHelper = createColumnHelper<IncomePlan>();

const STATUS_STYLES: Record<PlanStatus, string> = {
  planned: "bg-muted text-muted-foreground",
  executed: "bg-positive/15 text-positive",
  cancelled: "bg-negative/15 text-negative",
};

export function IncomePlanTable({
  plans,
  assets,
  onEdit,
  onDelete,
}: {
  plans: readonly IncomePlan[];
  assets: readonly Asset[];
  onEdit: (plan: IncomePlan) => void;
  onDelete: (plan: IncomePlan) => void;
}) {
  const [sorting, setSorting] = useState<SortingState>([{ id: "asset", desc: false }]);
  const [statusFilter, setStatusFilter] = useState<"" | PlanStatus>("");
  const [search, setSearch] = useState("");

  const assetsById = useMemo(() => new Map(assets.map((asset) => [asset.id, asset])), [assets]);

  const data = useMemo(
    () => plans.filter((plan) => (statusFilter ? plan.status === statusFilter : true)),
    [plans, statusFilter],
  );

  const matchesSearch: FilterFn<IncomePlan> = useMemo(
    () => (row, _columnId, filterValue: unknown) => {
      const query = String(filterValue ?? "").trim().toLowerCase();
      if (!query) return true;
      const plan = row.original;
      const asset = assetsById.get(plan.assetId);
      return [
        asset?.name,
        asset?.assetClassCode,
        asset?.currency,
        plan.incomeType,
        INCOME_TYPE_LABELS[plan.incomeType as IncomeType],
        plan.currency,
        plan.note,
        plan.status,
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase()
        .includes(query);
    },
    [assetsById],
  );

  const columns = useMemo(
    () => [
      columnHelper.accessor(
        (plan) => assetsById.get(plan.assetId)?.name ?? `#${plan.assetId}`,
        {
          id: "asset",
          header: "Position",
          cell: (info) => {
            const plan = info.row.original;
            const asset = assetsById.get(plan.assetId);
            return (
              <div>
                <div className="font-medium">{asset?.name ?? `#${plan.assetId}`}</div>
                <div className="text-xs text-muted-foreground">
                  {asset ? asset.assetClassCode : "position"}
                </div>
              </div>
            );
          },
        },
      ),
      columnHelper.accessor("incomeType", {
        header: "Type",
        cell: (info) => (
          <span className="rounded-full bg-muted px-2 py-0.5 text-xs font-medium text-muted-foreground">
            {INCOME_TYPE_LABELS[info.getValue()] ?? info.getValue()}
          </span>
        ),
      }),
      columnHelper.display({
        id: "planned",
        header: "Planned, net",
        cell: (info) => {
          const plan = info.row.original;
          return (
            <div>
              <div>{formatMoney(plan.plannedNet, plan.currency)}</div>
              <div className="text-xs text-muted-foreground">
                {formatMoney(plan.amountPerUnit, plan.currency)} ×{" "}
                {formatQuantity(plan.quantity)} · tax {formatPercent(plan.taxRate, 0)}
              </div>
            </div>
          );
        },
        meta: { align: "right" },
      }),
      columnHelper.display({
        id: "progress",
        header: "Filled",
        cell: (info) => {
          const plan = info.row.original;
          const pct = plan.plannedNet > 0 ? plan.filled / plan.plannedNet : null;
          const width = pct === null ? 0 : Math.min(100, Math.max(0, pct * 100));
          return (
            <div className="min-w-32">
              <div className="flex items-baseline justify-between gap-2 text-xs">
                <span>{formatMoney(plan.filled, plan.currency)}</span>
                <span className="text-muted-foreground">{formatPercent(pct, 0)}</span>
              </div>
              <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-muted">
                <div
                  className={cn(
                    "h-full rounded-full",
                    plan.status === "executed"
                      ? "bg-positive"
                      : plan.status === "cancelled"
                        ? "bg-negative/50"
                        : "bg-primary",
                  )}
                  style={{ width: `${width}%` }}
                />
              </div>
            </div>
          );
        },
        meta: { align: "right" },
      }),
      columnHelper.accessor("status", {
        header: "Status",
        cell: (info) => (
          <span
            className={cn(
              "rounded-full px-2 py-0.5 text-xs font-semibold capitalize",
              STATUS_STYLES[info.getValue()],
            )}
          >
            {info.getValue()}
          </span>
        ),
      }),
      columnHelper.accessor("note", {
        header: "Note",
        cell: (info) => (
          <span className="text-xs text-muted-foreground">{info.getValue() ?? "—"}</span>
        ),
        enableSorting: false,
      }),
      columnHelper.display({
        id: "actions",
        header: "",
        cell: (info) => {
          const plan = info.row.original;
          return (
            <div className="flex justify-end gap-1">
              <Button size="sm" onClick={() => onEdit(plan)}>
                Edit
              </Button>
              <Button size="sm" variant="danger" onClick={() => onDelete(plan)}>
                Delete
              </Button>
            </div>
          );
        },
      }),
    ],
    [assetsById, onEdit, onDelete],
  );

  const table = useReactTable({
    // The array is rendered as-is: TanStack memoises the row model by identity.
    data,
    columns,
    state: { sorting, globalFilter: search },
    onSortingChange: setSorting,
    onGlobalFilterChange: setSearch,
    globalFilterFn: matchesSearch,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    autoResetPageIndex: false,
  });

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <label className="flex-1 basis-48 space-y-1">
          <span className="block text-xs font-medium text-muted-foreground">Search</span>
          <Input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Position, type, note…"
          />
        </label>
        <label className="space-y-1">
          <span className="block text-xs font-medium text-muted-foreground">Status</span>
          <Select
            value={statusFilter}
            onChange={(event) => setStatusFilter(event.target.value as "" | PlanStatus)}
          >
            <option value="">All statuses</option>
            <option value="planned">Planned</option>
            <option value="executed">Executed</option>
            <option value="cancelled">Cancelled</option>
          </Select>
        </label>
      </div>

      {table.getRowModel().rows.length === 0 ? (
        <p className="rounded-lg border border-border bg-card px-4 py-6 text-sm text-muted-foreground">
          {plans.length === 0
            ? "No planned income for this month yet."
            : "Nothing matches the current filters."}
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
    </div>
  );
}
