import { ApiErrorPanel } from "@/components/api-error-panel";
import { TradesView } from "@/components/trades/trades-view";
import { describeError, fetchAssets, fetchTradesPage } from "@/lib/api";
import { resolveIdentity } from "@/lib/identity";
import {
  firstValue,
  parseDate,
  parseFlag,
  parsePage,
  parsePageSize,
  parsePositiveInt,
  parseSort,
  parseSortDir,
  type SearchParamValue,
} from "@/lib/pagination";
import type { TradeSortField, TradeType } from "@/lib/types";

export const dynamic = "force-dynamic";

const SORT_FIELDS: readonly TradeSortField[] = [
  "tradeDate",
  "tradeType",
  "quantity",
  "price",
  "fee",
];

function parseTradeType(value: SearchParamValue): TradeType | undefined {
  const raw = firstValue(value);
  return raw === "BUY" || raw === "SELL" ? raw : undefined;
}

export default async function TradesPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, SearchParamValue>>;
}) {
  const params = await searchParams;
  const identity = await resolveIdentity();
  if (!identity) return null;

  const page = parsePage(params.page);
  const { pageSize, explicit: sizeFromUrl } = parsePageSize(params.size);
  const assetId = parsePositiveInt(params.assetId);
  const tradeType = parseTradeType(params.type);
  const dateFrom = parseDate(params.from);
  const dateTo = parseDate(params.to);
  const includeTechnical = parseFlag(params.technical);
  const sortBy = parseSort(params.sort, SORT_FIELDS, "tradeDate");
  const sortDir = parseSortDir(params.dir, "desc");

  try {
    const [tradePage, assets] = await Promise.all([
      fetchTradesPage(identity, {
        limit: pageSize,
        offset: (page - 1) * pageSize,
        assetId,
        tradeType,
        dateFrom,
        dateTo,
        includeTechnical,
        sortBy,
        sortDir,
      }),
      fetchAssets(identity),
    ]);
    return (
      <TradesView
        trades={tradePage.items}
        total={tradePage.total}
        assets={assets}
        page={page}
        pageSize={pageSize}
        sizeFromUrl={sizeFromUrl}
        assetId={assetId ? String(assetId) : ""}
        tradeType={tradeType ?? ""}
        dateFrom={dateFrom ?? ""}
        dateTo={dateTo ?? ""}
        includeTechnical={includeTechnical}
        sortBy={sortBy}
        sortDir={sortDir}
      />
    );
  } catch (error) {
    return (
      <ApiErrorPanel
        title="Trades are unavailable"
        detail={describeError(error)}
        hint="The page reads /trades and /assets from the Eign API."
      />
    );
  }
}
