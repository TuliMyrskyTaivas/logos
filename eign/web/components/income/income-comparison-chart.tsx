"use client";

import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { formatMoney, toNumber } from "@/lib/format";
import type { IncomeSummary } from "@/lib/types";

const MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];

const COLORS = [
  "#2f6feb",
  "#2e9e6b",
  "#d9822b",
  "#8b5cf6",
  "#d64550",
  "#0ea5a4",
  "#a3a30f",
  "#7c8592",
];

type Datum = { month: string } & Record<string, string | number>;

function buildSeries(summaries: readonly IncomeSummary[]): Datum[] {
  return MONTHS.map((label, index) => {
    const datum: Datum = { month: label };
    for (const summary of summaries) {
      const key = `${summary.year}-${String(index + 1).padStart(2, "0")}`;
      const item = summary.months.find((month) => month.month.slice(0, 7) === key);
      datum[`year_${summary.year}`] = item?.actualBase ?? 0;
    }
    return datum;
  });
}

export function IncomeComparisonChart({
  summaries,
  options,
  currency,
}: {
  summaries: readonly IncomeSummary[];
  options: readonly number[];
  currency: string;
}) {
  if (summaries.length === 0) {
    return <p className="text-sm text-muted-foreground">Select at least one year to compare.</p>;
  }

  const hasData = summaries.some((summary) =>
    summary.months.some((month) => month.actualBase !== 0),
  );
  if (!hasData) {
    return (
      <p className="text-sm text-muted-foreground">
        No actual income in the selected years yet.
      </p>
    );
  }

  const data = buildSeries(summaries);
  const compact = new Intl.NumberFormat("en-US", {
    notation: "compact",
    maximumFractionDigits: 1,
  });
  const colorOf = (year: number) => {
    const index = options.indexOf(year);
    return COLORS[(index >= 0 ? index : year) % COLORS.length] ?? "#7c8592";
  };

  return (
    <div className="h-72 w-full">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid stroke="#94a3b8" strokeOpacity={0.3} strokeDasharray="3 3" vertical={false} />
          <XAxis dataKey="month" tick={{ fontSize: 12 }} tickLine={false} axisLine={false} />
          <YAxis
            tick={{ fontSize: 12 }}
            tickLine={false}
            axisLine={false}
            width={64}
            tickFormatter={(value: number) => compact.format(value)}
          />
          <Tooltip
            formatter={(value, name) => [
              formatMoney(toNumber(value), currency),
              typeof name === "string" ? name : String(name ?? ""),
            ]}
          />
          <Legend iconType="circle" formatter={(value) => String(value)} />
          {summaries.map((summary) => (
            <Line
              key={summary.year}
              type="monotone"
              dataKey={`year_${summary.year}`}
              name={String(summary.year)}
              stroke={colorOf(summary.year)}
              strokeWidth={2}
              dot={{ r: 2 }}
              activeDot={{ r: 4 }}
              isAnimationActive={false}
            />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
