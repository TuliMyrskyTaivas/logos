export const PAGE_SIZE_OPTIONS = [10, 25, 50, 100] as const;

export type PageSize = (typeof PAGE_SIZE_OPTIONS)[number];

export const DEFAULT_PAGE_SIZE: PageSize = 50;

export type SortDirection = "asc" | "desc";

export type SearchParamValue = string | string[] | undefined;

export function firstValue(value: SearchParamValue): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

export function parsePage(value: SearchParamValue): number {
  const parsed = Number(firstValue(value));
  return Number.isInteger(parsed) && parsed > 0 ? parsed : 1;
}

export function parsePageSize(value: SearchParamValue): {
  pageSize: PageSize;
  explicit: boolean;
} {
  const raw = firstValue(value);
  if (raw === undefined) {
    return { pageSize: DEFAULT_PAGE_SIZE, explicit: false };
  }
  const parsed = Number(raw);
  const pageSize = PAGE_SIZE_OPTIONS.find((option) => option === parsed);
  if (pageSize === undefined) {
    return { pageSize: DEFAULT_PAGE_SIZE, explicit: false };
  }
  return { pageSize, explicit: true };
}

export function parseSearch(value: SearchParamValue): string {
  return (firstValue(value) ?? "").trim();
}

export function parseFlag(value: SearchParamValue): boolean {
  const raw = firstValue(value);
  return raw === "1" || raw === "true";
}

export function parsePositiveInt(value: SearchParamValue): number | undefined {
  const parsed = Number(firstValue(value));
  return Number.isInteger(parsed) && parsed > 0 ? parsed : undefined;
}

export function parseDate(value: SearchParamValue): string | undefined {
  const raw = firstValue(value);
  if (!raw || !/^\d{4}-\d{2}-\d{2}$/.test(raw)) return undefined;
  return raw;
}

export function parseSort<T extends string>(
  value: SearchParamValue,
  allowed: readonly T[],
  fallback: T,
): T {
  const raw = firstValue(value);
  return raw !== undefined && allowed.includes(raw as T) ? (raw as T) : fallback;
}

export function parseSortDir(value: SearchParamValue, fallback: SortDirection): SortDirection {
  const raw = firstValue(value);
  return raw === "asc" || raw === "desc" ? raw : fallback;
}

export function updateQuery(
  pathname: string,
  current: { toString(): string },
  updates: Record<string, string | number | null | undefined>,
): string {
  const params = new URLSearchParams(current.toString());
  for (const [key, value] of Object.entries(updates)) {
    if (value === null || value === undefined || value === "") {
      params.delete(key);
    } else {
      params.set(key, String(value));
    }
  }
  const query = params.toString();
  return query ? `${pathname}?${query}` : pathname;
}
