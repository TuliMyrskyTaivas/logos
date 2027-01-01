"use client";

import {
  createColumnHelper,
  flexRender,
  getCoreRowModel,
  useReactTable,
  type SortingState,
} from "@tanstack/react-table";
import { useCallback, useMemo } from "react";

import type { Asset, Trade, TradeRole, TradeSortField, TradeType } from "@/lib/types";
import { formatDate, formatMoney, formatQuantity } from "@/lib/format";
import type { PageSize, SortDirection } from "@/lib/pagination";
import { useTableQuery } from "@/lib/use-table-query";
import { cn } from "@/lib/utils";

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

const columnHelper = createColumnHelper<Trade>();

const USER_ROLES: ReadonlySet<TradeRole> = new Set(["TRADE", "DEPOSIT", "WITHDRAWAL"]);
const ROLE_LABELS: Record<TradeRole, string> = {
  TRADE: "Trade",
  DEPOSIT: "Deposit",
  WITHDRAWAL: "Withdrawal",
  OPENING_BALANCE: "Opening balance",
  REDEMPTION: "Redemption",
  TRANSFER: "Transfer",
  CONVERSION: "Conversion",
  SPLIT_CREDIT: "Split credit",
  TAX_REBALANCE: "Tax rebalance",
  TRADE_SETTLEMENT: "Trade settlement",
  INCOME_SETTLEMENT: "Income credit",
  CASH_FEE: "Fee",
  CASH_TAX: "Tax",
  CASH_CONVERSION: "FX conversion",
  CASH_TRANSFER: "Cash transfer",
  CASH_ADJUSTMENT: "Adjustment",
};

function isTechnicalRole(role: TradeRole): boolean {
  return !USER_ROLES.has(role);
}

export function TradesTable({
  trades,
  total,
  assets,
  page,
  pageSize,
  sizeFromUrl,
  assetId,
  tradeType,
  dateFrom,
  dateTo,
  includeTechnical,
  sortBy,
  sortDir,
  onEdit,
  onDelete,
}: {
  trades: Trade[];
  total: number;
  assets: readonly Asset[];
  page: number;
  pageSize: PageSize;
  sizeFromUrl: boolean;
  assetId: string;
  tradeType: "" | TradeType;
  dateFrom: string;
  dateTo: string;
  includeTechnical: boolean;
  sortBy: TradeSortField;
  sortDir: SortDirection;
  onEdit: (trade: Trade) => void;
  onDelete: (trade: Trade) => void;
}) {
  const replaceQuery = useTableQuery();
  const sorting: SortingState = useMemo(
    () => [{ id: sortBy, desc: sortDir === "desc" }],
    [sortBy, sortDir],
  );

  const assetsById = useMemo(
    () => new Map(assets.map((asset) => [asset.id, asset])),
    [assets],
  );
  const isCashTrade = useCallback(
    (trade: Trade) => assetsById.get(trade.assetId)?.assetClassCode === "CASH",
    [assetsById],
  );

  const columns = useMemo(
    () => [
      columnHelper.accessor("tradeDate", {
        header: "Date",
        cell: (info) => formatDate(info.getValue()),
      }),
      columnHelper.accessor("assetId", {
        header: "Position",
        cell: (info) => {
          const asset = assetsById.get(info.getValue());
          return (
            <div>
              <div className="font-medium">{asset?.name ?? `#${info.getValue()}`}</div>
              {asset ? (
                <div className="text-xs text-muted-foreground">{asset.assetClassCode}</div>
              ) : null}
            </div>
          );
        },
        enableSorting: false,
      }),
      columnHelper.accessor("tradeRole", {
        header: "Role",
        cell: (info) => {
          const role = info.getValue();
          const technical = isTechnicalRole(role);
          return (
            <span
              title={role}
              className={cn(
                "rounded-full px-2 py-0.5 text-xs font-medium",
                technical
                  ? "bg-muted text-muted-foreground"
                  : "bg-primary/10 text-foreground",
              )}
            >
              {ROLE_LABELS[role] ?? role}
            </span>
          );
        },
        enableSorting: false,
      }),
      columnHelper.accessor("tradeType", {
        header: "Direction",
        cell: (info) => {
          const value = info.getValue();
          const label = isCashTrade(info.row.original)
            ? value === "BUY"
              ? "Deposit"
              : "Withdraw"
            : value;
          return (
            <span
              className={cn(
                "rounded-full px-2 py-0.5 text-xs font-semibold",
                value === "BUY"
                  ? "bg-positive/15 text-positive"
                  : "bg-negative/15 text-negative",
              )}
            >
              {label}
            </span>
          );
        },
      }),
      columnHelper.accessor("quantity", {
        header: "Quantity",
        cell: (info) =>
          isCashTrade(info.row.original) ? "—" : formatQuantity(info.getValue()),
        meta: { align: "right" },
      }),
      columnHelper.accessor("price", {
        header: "Price",
        cell: (info) =>
          isCashTrade(info.row.original)
            ? "—"
            : formatMoney(info.getValue(), info.row.original.currency),
        meta: { align: "right" },
      }),
      columnHelper.accessor("fee", {
        header: "Fee",
        cell: (info) =>
          isCashTrade(info.row.original)
            ? "—"
            : formatMoney(info.getValue(), info.row.original.currency),
        meta: { align: "right" },
      }),
      columnHelper.display({
        id: "amount",
        header: "Amount",
        cell: (info) => {
          const trade = info.row.original;
          return formatMoney(trade.amount, trade.currency);
        },
        meta: { align: "right" },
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
          const trade = info.row.original;
          if (isTechnicalRole(trade.tradeRole)) {
            return (
              <div className="text-right text-xs text-muted-foreground">Technical</div>
            );
          }
          return (
            <div className="flex justify-end gap-1">
              <Button size="sm" onClick={() => onEdit(trade)}>
                Edit
              </Button>
              <Button size="sm" variant="danger" onClick={() => onDelete(trade)}>
                Delete
              </Button>
            </div>
          );
        },
      }),
    ],
    [isCashTrade, onEdit, onDelete],
  );

  const table = useReactTable({
    // The array is rendered as-is: TanStack memoises the row model by identity.
    data: trades,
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

  const hasFilters =
    assetId.length > 0 ||
    tradeType.length > 0 ||
    dateFrom.length > 0 ||
    dateTo.length > 0 ||
    includeTechnical;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <label className="space-y-1">
          <span className="block text-xs font-medium text-muted-foreground">Position</span>
          <Select
            value={assetId}
            onChange={(event) =>
              replaceQuery({ assetId: event.target.value || null, page: null })
            }
          >
            <option value="">All positions</option>
            {assets.map((asset) => (
              <option key={asset.id} value={asset.id}>
                {asset.name}
              </option>
            ))}
          </Select>
        </label>
        <label className="space-y-1">
          <span className="block text-xs font-medium text-muted-foreground">Direction</span>
          <Select
            value={tradeType}
            onChange={(event) =>
              replaceQuery({ type: event.target.value || null, page: null })
            }
          >
            <option value="">All</option>
            <option value="BUY">BUY</option>
            <option value="SELL">SELL</option>
          </Select>
        </label>
        <label className="space-y-1">
          <span className="block text-xs font-medium text-muted-foreground">From</span>
          <Input
            type="date"
            value={dateFrom}
            onChange={(event) =>
              replaceQuery({ from: event.target.value || null, page: null })
            }
          />
        </label>
        <label className="space-y-1">
          <span className="block text-xs font-medium text-muted-foreground">To</span>
          <Input
            type="date"
            value={dateTo}
            onChange={(event) =>
              replaceQuery({ to: event.target.value || null, page: null })
            }
          />
        </label>
        <label className="flex cursor-pointer items-center gap-2 pb-1.5 text-sm text-muted-foreground">
          <input
            type="checkbox"
            checked={includeTechnical}
            onChange={(event) =>
              replaceQuery({
                technical: event.target.checked ? "1" : null,
                page: null,
              })
            }
            className="h-4 w-4 cursor-pointer rounded border-border accent-primary"
          />
          <span>Show technical rows</span>
        </label>
      </div>

      {table.getRowModel().rows.length === 0 ? (
        <p className="rounded-lg border border-border bg-card px-4 py-6 text-sm text-muted-foreground">
          {total === 0
            ? hasFilters
              ? "Nothing matches the current filters."
              : "No trades yet. Register the first one to build the position history."
            : "No trades on this page."}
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

      <PaginationControls
        page={page}
        pageSize={pageSize}
        total={total}
        storageKey="eign.trades.pageSize"
        sizeFromUrl={sizeFromUrl}
      />
    </div>
  );
}
