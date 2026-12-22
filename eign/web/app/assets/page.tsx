import { ApiErrorPanel } from "@/components/api-error-panel";
import { AssetsView } from "@/components/assets/assets-view";
import {
  describeError,
  fetchAssetClasses,
  fetchAssetsPage,
  fetchTrades,
} from "@/lib/api";
import { resolveIdentity } from "@/lib/identity";
import {
  parseFlag,
  parsePage,
  parsePageSize,
  parsePositiveInt,
  parseSearch,
  parseSort,
  parseSortDir,
  type SearchParamValue,
} from "@/lib/pagination";
import type { AssetSortField } from "@/lib/types";

export const dynamic = "force-dynamic";

const SORT_FIELDS: readonly AssetSortField[] = ["name", "assetClassCode", "quantity"];

export default async function AssetsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, SearchParamValue>>;
}) {
  const params = await searchParams;
  const identity = await resolveIdentity();
  if (!identity) return null;

  const page = parsePage(params.page);
  const { pageSize, explicit: sizeFromUrl } = parsePageSize(params.size);
  const search = parseSearch(params.search);
  const classId = parsePositiveInt(params.classId);
  const showZero = parseFlag(params.showZero);
  const sortBy = parseSort(params.sort, SORT_FIELDS, "name");
  const sortDir = parseSortDir(params.dir, "asc");

  try {
    const [assetPage, classes, trades] = await Promise.all([
      fetchAssetsPage(identity, {
        limit: pageSize,
        offset: (page - 1) * pageSize,
        assetClassId: classId,
        search: search || undefined,
        excludeZero: !showZero,
        sortBy,
        sortDir,
      }),
      fetchAssetClasses(identity),
      fetchTrades(identity),
    ]);
    const lockedAssetIds = [...new Set(trades.map((trade) => trade.assetId))];

    return (
      <AssetsView
        assets={assetPage.items}
        total={assetPage.total}
        classes={classes}
        lockedAssetIds={lockedAssetIds}
        page={page}
        pageSize={pageSize}
        sizeFromUrl={sizeFromUrl}
        search={search}
        classId={classId ? String(classId) : ""}
        showZero={showZero}
        sortBy={sortBy}
        sortDir={sortDir}
      />
    );
  } catch (error) {
    return (
      <ApiErrorPanel
        title="Positions are unavailable"
        detail={describeError(error)}
        hint="The page reads /assets, /asset-classes and /trades from the Eign API."
      />
    );
  }
}
