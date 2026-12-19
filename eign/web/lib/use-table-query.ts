"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback } from "react";

import { updateQuery } from "./pagination";

export function useTableQuery(): (
  updates: Record<string, string | number | null | undefined>,
) => void {
  const pathname = usePathname();
  const router = useRouter();
  const searchParams = useSearchParams();

  return useCallback(
    (updates) => {
      router.replace(updateQuery(pathname, searchParams, updates), { scroll: false });
    },
    [pathname, router, searchParams],
  );
}
