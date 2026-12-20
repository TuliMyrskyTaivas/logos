import type { IncomeType } from "./types";

export const INCOME_TYPES: readonly IncomeType[] = [
  "dividend",
  "coupon",
  "interest",
  "other",
];

export const INCOME_TYPE_LABELS: Record<IncomeType, string> = {
  dividend: "Dividend",
  coupon: "Coupon",
  interest: "Interest",
  other: "Other",
};
