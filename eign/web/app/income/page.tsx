import { ApiErrorPanel } from "@/components/api-error-panel";
import { IncomeView } from "@/components/income/income-view";
import {
  describeError,
  fetchAssets,
  fetchIncomePage,
  fetchIncomeSummary,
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
    const [incomePage, summary, assets] = await Promise.all([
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
    ]);
    return (
      <IncomeView
        rows={incomePage.items}
        total={incomePage.total}
        summary={summary}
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
        hint="The page reads /income, /income/summary and /assets from the Eign API."
      />
    );
  }
}
