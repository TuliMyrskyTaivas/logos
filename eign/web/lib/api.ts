import { identityHeaders, type Identity } from "./identity";
import type { SortDirection } from "./pagination";
import {
  ApiError,
  errorDetail,
  type Asset,
  type AssetClassInfo,
  type AssetPage,
  type AssetSortField,
  type CurrentUser,
  type Goal,
  type GoalProgress,
  type IncomePage,
  type IncomePlan,
  type IncomePlanFact,
  type IncomeSortField,
  type IncomeSummary,
  type IncomeType,
  type Performance,
  type PortfolioSummary,
  type Trade,
  type TradePage,
  type TradePlan,
  type TradeRole,
  type TradeSortField,
  type TradeType,
  type UserRecord,
} from "./types";

export type {
  Asset,
  AssetClassInfo,
  AssetCreate,
  AssetPage,
  AssetSortField,
  AssetUnit,
  AssetUpdate,
  CurrentUser,
  Goal,
  GoalAllocation,
  GoalAllocationProgress,
  GoalProgress,
  GoalUpdate,
  IncomeCreate,
  IncomePage,
  IncomePlan,
  IncomePlanCreate,
  IncomePlanFact,
  IncomePlanUpdate,
  IncomeSortField,
  IncomeSummary,
  IncomeType,
  IncomeUpdate,
  MonthlyIncome,
  MonthlyPerformance,
  Performance,
  PlanStatus,
  PlanStatusInput,
  PortfolioClassSummary,
  PortfolioPosition,
  PortfolioSummary,
  Trade,
  TradeCreate,
  TradePage,
  TradePlan,
  TradePlanCreate,
  TradePlanUpdate,
  TradeRole,
  TradeSortField,
  TradeType,
  TradeUpdate,
  UserRecord,
  UserRole,
} from "./types";
export { ApiError, describeError, isAuthError } from "./types";

function baseUrl(): string {
  return (process.env.EIGN_API_URL ?? "http://localhost:8080").replace(/\/+$/, "");
}

/**
 * Server-side GET against the Eign API.
 *
 * Server components and route handlers use this; browser code goes through the
 * same-origin `/api/*` proxy (`lib/client-api.ts`) instead.
 */
async function request<T>(identity: Identity, path: string): Promise<T> {
  const response = await fetch(`${baseUrl()}${path}`, {
    headers: identityHeaders(identity),
    cache: "no-store",
  });
  if (!response.ok) {
    throw new ApiError(response.status, await errorDetail(response));
  }
  return (await response.json()) as T;
}

export function fetchCurrentUser(identity: Identity): Promise<CurrentUser> {
  return request<CurrentUser>(identity, "/auth/me");
}

export function fetchPortfolioSummary(identity: Identity): Promise<PortfolioSummary> {
  return request<PortfolioSummary>(identity, "/portfolio/summary");
}

export function fetchPerformance(identity: Identity): Promise<Performance> {
  return request<Performance>(identity, "/portfolio/performance");
}

export function fetchAssetClasses(identity: Identity): Promise<AssetClassInfo[]> {
  return request<AssetClassInfo[]>(identity, "/asset-classes");
}

function queryString(
  params: Record<string, string | number | boolean | null | undefined>,
): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    search.set(key, String(value));
  }
  const query = search.toString();
  return query ? `?${query}` : "";
}

export function fetchAssets(identity: Identity): Promise<Asset[]> {
  return request<Asset[]>(identity, "/assets");
}

export type AssetsPageQuery = {
  limit: number;
  offset: number;
  assetClassId?: number;
  search?: string;
  excludeZero?: boolean;
  sortBy?: AssetSortField;
  sortDir?: SortDirection;
};

export function fetchAssetsPage(
  identity: Identity,
  query: AssetsPageQuery,
): Promise<AssetPage> {
  return request<AssetPage>(identity, `/assets${queryString(query)}`);
}

export function fetchTrades(identity: Identity): Promise<Trade[]> {
  return request<Trade[]>(identity, "/trades?includeTechnical=true");
}

export type TradesPageQuery = {
  limit: number;
  offset: number;
  assetId?: number;
  tradeType?: TradeType;
  dateFrom?: string;
  dateTo?: string;
  includeTechnical?: boolean;
  sortBy?: TradeSortField;
  sortDir?: SortDirection;
};

export function fetchTradesPage(
  identity: Identity,
  query: TradesPageQuery,
): Promise<TradePage> {
  return request<TradePage>(identity, `/trades${queryString(query)}`);
}

export type IncomePageQuery = {
  limit: number;
  offset: number;
  year?: number;
  assetId?: number;
  noAsset?: boolean;
  incomeType?: IncomeType;
  search?: string;
  sortBy?: IncomeSortField;
  sortDir?: SortDirection;
};

export function fetchIncomePage(
  identity: Identity,
  query: IncomePageQuery,
): Promise<IncomePage> {
  return request<IncomePage>(identity, `/income${queryString(query)}`);
}

export function fetchIncomeRows(
  identity: Identity,
  year: number,
): Promise<IncomePlanFact[]> {
  return request<IncomePlanFact[]>(identity, `/income?year=${year}`);
}

export function fetchIncomeSummary(
  identity: Identity,
  year: number,
): Promise<IncomeSummary> {
  return request<IncomeSummary>(identity, `/income/summary?year=${year}`);
}

export function fetchIncomeYears(identity: Identity): Promise<number[]> {
  return request<number[]>(identity, "/income/years");
}

export function fetchTradePlans(identity: Identity, month: string): Promise<TradePlan[]> {
  return request<TradePlan[]>(identity, `/trade-plan?month=${month}-01`);
}

export function fetchIncomePlans(identity: Identity, month: string): Promise<IncomePlan[]> {
  return request<IncomePlan[]>(identity, `/income-plan?month=${month}-01`);
}

export function fetchGoals(identity: Identity): Promise<Goal> {
  return request<Goal>(identity, "/goals");
}

export function fetchGoalProgress(identity: Identity): Promise<GoalProgress> {
  return request<GoalProgress>(identity, "/goals/progress");
}

export function fetchUsers(identity: Identity): Promise<UserRecord[]> {
  return request<UserRecord[]>(identity, "/users");
}
