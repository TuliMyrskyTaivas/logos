import { ApiErrorPanel } from "@/components/api-error-panel";
import { IncomeView } from "@/components/income/income-view";
import {
  describeError,
  fetchAssets,
  fetchIncomePage,
  fetchIncomeSummary,
  fetchIncomeYears,
} from "@/lib/api";
import { resolveIdentity } from "@/lib/identity";
import {
  firstValue,
  parsePage,
  parsePageSize,
  parsePositiveInt,
  parseSearch,
  parseSort,
  parseSortDir,
  type SearchParamValue,
} from "@/lib/pagination";
import type { IncomeSortField, IncomeType } from "@/lib/types";

export const dynamic = "force-dynamic";

const SORT_FIELDS: readonly IncomeSortField[] = ["month", "incomeType"];
const INCOME_TYPES: readonly IncomeType[] = ["dividend", "coupon", "interest", "other"];

function resolveYear(value: SearchParamValue): number {
  const parsed = Number(firstValue(value));
  const current = new Date().getUTCFullYear();
  if (!Number.isInteger(parsed) || parsed < 2000 || parsed > 2200) return current;
  return parsed;
}

function parseIncomeType(value: SearchParamValue): IncomeType | undefined {
  const raw = firstValue(value);
  return raw !== undefined && INCOME_TYPES.includes(raw as IncomeType)
    ? (raw as IncomeType)
    : undefined;
}

function parseCompareYears(value: SearchParamValue): number[] | null {
  const raw = firstValue(value);
  if (raw === undefined) return null;
  const years = raw
    .split(",")
    .map((part) => Number(part.trim()))
    .filter((year) => Number.isInteger(year) && year >= 2000 && year <= 2200);
  return [...new Set(years)].sort((a, b) => b - a);
}

function resolveCompareYears(
  value: SearchParamValue,
  selectedYear: number,
  availableYears: readonly number[],
): number[] {
  const explicit = parseCompareYears(value);
  if (explicit !== null && explicit.length > 0) return explicit;
  const previous = availableYears.filter((year) => year < selectedYear);
  return [...new Set([selectedYear, ...previous])].sort((a, b) => b - a);
}

export default async function IncomePage({
  searchParams,
}: {
  searchParams: Promise<Record<string, SearchParamValue>>;
}) {
  const params = await searchParams;
  const identity = await resolveIdentity();
  if (!identity) return null;

  const year = resolveYear(params.year);
  const page = parsePage(params.page);
  const { pageSize, explicit: sizeFromUrl } = parsePageSize(params.size);
  const search = parseSearch(params.search);
  const incomeType = parseIncomeType(params.type);
  const assetRaw = firstValue(params.assetId);
  const noAsset = assetRaw === "none";
  const assetId = noAsset ? undefined : parsePositiveInt(params.assetId);
  const sortBy = parseSort(params.sort, SORT_FIELDS, "month");
  const sortDir = parseSortDir(params.dir, "desc");

  try {
    const [incomePage, summary, assets, availableYears] = await Promise.all([
      fetchIncomePage(identity, {
        limit: pageSize,
        offset: (page - 1) * pageSize,
        year,
        assetId,
        noAsset,
        incomeType,
        search: search || undefined,
        sortBy,
        sortDir,
      }),
      fetchIncomeSummary(identity, year),
      fetchAssets(identity),
      fetchIncomeYears(identity),
    ]);
    const compareYears = resolveCompareYears(params.compare, year, availableYears);
    const compareOptions = [
      ...new Set([year, ...compareYears, ...availableYears]),
    ].sort((a, b) => b - a);
    const compareSummaries = await Promise.all(
      compareYears.map((compareYear) =>
        compareYear === year ? summary : fetchIncomeSummary(identity, compareYear),
      ),
    );
    return (
      <IncomeView
        rows={incomePage.items}
        total={incomePage.total}
        summary={summary}
        compareYears={compareYears}
        compareOptions={compareOptions}
        compareSummaries={compareSummaries}
        assets={assets}
        page={page}
        pageSize={pageSize}
        sizeFromUrl={sizeFromUrl}
        search={search}
        incomeType={incomeType ?? ""}
        assetIdFilter={noAsset ? "none" : assetId ? String(assetId) : ""}
        sortBy={sortBy}
        sortDir={sortDir}
      />
    );
  } catch (error) {
    return (
      <ApiErrorPanel
        title="Income is unavailable"
        detail={describeError(error)}
        hint="The page reads /income, /income/summary, /income/years and /assets from the Eign API."
      />
    );
  }
}
