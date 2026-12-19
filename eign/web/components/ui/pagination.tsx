"use client";

import { useEffect } from "react";

import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/field";
import {
  PAGE_SIZE_OPTIONS,
  updateQuery,
  type PageSize,
} from "@/lib/pagination";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

export function PaginationControls({
  page,
  pageSize,
  total,
  storageKey,
  sizeFromUrl,
}: {
  page: number;
  pageSize: PageSize;
  total: number;
  storageKey: string;
  sizeFromUrl: boolean;
}) {
  const pathname = usePathname();
  const router = useRouter();
  const searchParams = useSearchParams();

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const visiblePage = Math.min(page, totalPages);

  useEffect(() => {
    if (sizeFromUrl) return;
    const stored = Number(window.localStorage.getItem(storageKey));
    if (PAGE_SIZE_OPTIONS.includes(stored as PageSize) && stored !== pageSize) {
      router.replace(
        updateQuery(pathname, searchParams, {
          size: stored,
          page: null,
        }),
        { scroll: false },
      );
    }
  }, [pageSize, pathname, router, searchParams, sizeFromUrl, storageKey]);

  useEffect(() => {
    if (total > 0 && page > totalPages) {
      router.replace(
        updateQuery(pathname, searchParams, {
          page: totalPages > 1 ? totalPages : null,
        }),
        { scroll: false },
      );
    }
  }, [page, pathname, router, searchParams, total, totalPages]);

  function goTo(next: number) {
    if (next < 1 || next > totalPages || next === page) return;
    router.replace(
      updateQuery(pathname, searchParams, { page: next > 1 ? next : null }),
      { scroll: false },
    );
  }

  function changePageSize(value: string) {
    const next = Number(value) as PageSize;
    window.localStorage.setItem(storageKey, String(next));
    router.replace(
      updateQuery(pathname, searchParams, { size: next, page: null }),
      { scroll: false },
    );
  }

  const start = total === 0 ? 0 : (visiblePage - 1) * pageSize + 1;
  const end = total === 0 ? 0 : Math.min(total, visiblePage * pageSize);

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-3">
      <p className="text-xs text-muted-foreground">
        {total === 0 ? "No rows" : `Showing ${start}–${end} of ${total}`}
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2 text-xs text-muted-foreground">
          <span>Rows per page</span>
          <Select
            value={String(pageSize)}
            onChange={(event) => changePageSize(event.target.value)}
            className="w-auto"
          >
            {PAGE_SIZE_OPTIONS.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </Select>
        </label>
        <div className="flex items-center gap-2">
          <Button size="sm" onClick={() => goTo(page - 1)} disabled={page <= 1}>
            Previous
          </Button>
          <span className="text-xs text-muted-foreground">
            Page {visiblePage} of {totalPages}
          </span>
          <Button size="sm" onClick={() => goTo(page + 1)} disabled={page >= totalPages}>
            Next
          </Button>
        </div>
      </div>
    </div>
  );
}
