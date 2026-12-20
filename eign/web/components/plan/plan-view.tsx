"use client";

import { useRouter } from "next/navigation";
import { useCallback, useMemo, useState } from "react";

import {
  ApiError,
  type Asset,
  type AssetClassInfo,
  type IncomePlan,
  type TradePlan,
} from "@/lib/types";
import { deleteResource } from "@/lib/client-api";
import { formatMonth } from "@/lib/format";

import { KpiCard } from "@/components/kpi-card";
import { IncomePlanForm } from "@/components/plan/income-plan-form";
import { IncomePlanTable } from "@/components/plan/income-plan-table";
import { PlanForm } from "@/components/plan/plan-form";
import { PlanTable } from "@/components/plan/plan-table";
import { Button } from "@/components/ui/button";
import { SectionCard } from "@/components/ui/card";
import { FormError, Input } from "@/components/ui/field";
import { Modal } from "@/components/ui/modal";

type TradeFormTarget = { kind: "create" } | { kind: "edit"; plan: TradePlan };
type IncomeFormTarget = { kind: "create" } | { kind: "edit"; plan: IncomePlan };

export function PlanView({
  plans,
  incomePlans,
  assets,
  classes,
  month,
  defaultTaxRate,
}: {
  plans: readonly TradePlan[];
  incomePlans: readonly IncomePlan[];
  assets: readonly Asset[];
  classes: readonly AssetClassInfo[];
  /** Selected month as `YYYY-MM`. */
  month: string;
  /** User's income tax rate from settings (0.13 = 13 %). */
  defaultTaxRate: number;
}) {
  const router = useRouter();
  const [tradeTarget, setTradeTarget] = useState<TradeFormTarget | null>(null);
  const [deletingTrade, setDeletingTrade] = useState<TradePlan | null>(null);
  const [tradeDeleteError, setTradeDeleteError] = useState<string | null>(null);
  const [tradeBusy, setTradeBusy] = useState(false);
  const [incomeTarget, setIncomeTarget] = useState<IncomeFormTarget | null>(null);
  const [deletingIncome, setDeletingIncome] = useState<IncomePlan | null>(null);
  const [incomeDeleteError, setIncomeDeleteError] = useState<string | null>(null);
  const [incomeBusy, setIncomeBusy] = useState(false);

  const handleTradeEdit = useCallback((plan: TradePlan) => {
    setTradeTarget({ kind: "edit", plan });
  }, []);
  const handleTradeDelete = useCallback((plan: TradePlan) => {
    setTradeDeleteError(null);
    setDeletingTrade(plan);
  }, []);
  const handleIncomeEdit = useCallback((plan: IncomePlan) => {
    setIncomeTarget({ kind: "edit", plan });
  }, []);
  const handleIncomeDelete = useCallback((plan: IncomePlan) => {
    setIncomeDeleteError(null);
    setDeletingIncome(plan);
  }, []);

  const tradeCounts = useMemo(() => {
    const executed = plans.filter((plan) => plan.status === "executed").length;
    const cancelled = plans.filter((plan) => plan.status === "cancelled").length;
    return { executed, cancelled, open: plans.length - executed - cancelled };
  }, [plans]);

  const incomeCounts = useMemo(() => {
    const executed = incomePlans.filter((plan) => plan.status === "executed").length;
    const cancelled = incomePlans.filter((plan) => plan.status === "cancelled").length;
    return { executed, cancelled, open: incomePlans.length - executed - cancelled };
  }, [incomePlans]);

  const incomeAssets = useMemo(
    () => assets.filter((asset) => asset.quantity > 0),
    [assets],
  );

  async function confirmTradeDelete() {
    if (!deletingTrade) return;
    setTradeBusy(true);
    setTradeDeleteError(null);
    try {
      await deleteResource(`/trade-plan/${deletingTrade.id}`);
      setDeletingTrade(null);
      router.refresh();
    } catch (caught) {
      setTradeDeleteError(
        caught instanceof ApiError ? caught.detail : "Could not delete the plan.",
      );
    } finally {
      setTradeBusy(false);
    }
  }

  async function confirmIncomeDelete() {
    if (!deletingIncome) return;
    setIncomeBusy(true);
    setIncomeDeleteError(null);
    try {
      await deleteResource(`/income-plan/${deletingIncome.id}`);
      setDeletingIncome(null);
      router.refresh();
    } catch (caught) {
      setIncomeDeleteError(
        caught instanceof ApiError ? caught.detail : "Could not delete the income plan.",
      );
    } finally {
      setIncomeBusy(false);
    }
  }

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Financial plan</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Plan trades and income for {formatMonth(`${month}-01`)}; trade progress counts the
            month&apos;s trades, income progress counts actual income in the same currency.
          </p>
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <label className="space-y-1">
            <span className="block text-xs font-medium text-muted-foreground">Month</span>
            <Input
              type="month"
              value={month}
              onChange={(event) => {
                if (/^\d{4}-\d{2}$/.test(event.target.value)) {
                  router.push(`/plan?month=${event.target.value}`);
                }
              }}
            />
          </label>
          <Button variant="primary" onClick={() => setTradeTarget({ kind: "create" })}>
            Plan a trade
          </Button>
          <Button
            variant="primary"
            onClick={() => setIncomeTarget({ kind: "create" })}
            disabled={incomeAssets.length === 0}
          >
            Plan income
          </Button>
        </div>
      </header>

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard label="Trade plans" value={String(plans.length)} hint="In the selected month" />
        <KpiCard
          label="Trades executed"
          value={String(tradeCounts.executed)}
          tone={tradeCounts.executed > 0 ? "positive" : "neutral"}
          hint="Target reached by the month's trades"
        />
        <KpiCard label="Trades open" value={String(tradeCounts.open)} hint="Not executed yet" />
        <KpiCard label="Trades cancelled" value={String(tradeCounts.cancelled)} />
      </div>

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard
          label="Income plans"
          value={String(incomePlans.length)}
          hint="In the selected month"
        />
        <KpiCard
          label="Income executed"
          value={String(incomeCounts.executed)}
          tone={incomeCounts.executed > 0 ? "positive" : "neutral"}
          hint="Actual income reached the target"
        />
        <KpiCard label="Income open" value={String(incomeCounts.open)} hint="Not received yet" />
        <KpiCard label="Income cancelled" value={String(incomeCounts.cancelled)} />
      </div>

      <SectionCard
        title="Planned trades"
        description="Overfulfilment counts: reaching the target is enough"
      >
        <PlanTable
          plans={plans}
          assets={assets}
          classes={classes}
          onEdit={handleTradeEdit}
          onDelete={handleTradeDelete}
        />
      </SectionCard>

      <SectionCard
        title="Planned income"
        description="Progress comes from actual income for the same position, month, type and currency"
      >
        <IncomePlanTable
          plans={incomePlans}
          assets={assets}
          onEdit={handleIncomeEdit}
          onDelete={handleIncomeDelete}
        />
      </SectionCard>

      <Modal
        open={tradeTarget !== null}
        title={tradeTarget?.kind === "edit" ? "Change the planned trade" : "Plan a trade"}
        description="A plan is expressed either in money or in units, and targets a position or a whole class."
        onClose={() => setTradeTarget(null)}
      >
        {tradeTarget ? (
          <PlanForm
            assets={assets}
            classes={classes}
            plan={tradeTarget.kind === "edit" ? tradeTarget.plan : null}
            month={month}
            onCancel={() => setTradeTarget(null)}
            onSaved={() => {
              setTradeTarget(null);
              router.refresh();
            }}
          />
        ) : null}
      </Modal>

      <Modal
        open={incomeTarget !== null}
        title={
          incomeTarget?.kind === "edit" ? "Change the planned income" : "Plan income"
        }
        description="Income is planned for one position; progress counts received income in the same currency."
        onClose={() => setIncomeTarget(null)}
      >
        {incomeTarget ? (
          <IncomePlanForm
            assets={incomeAssets}
            plan={incomeTarget.kind === "edit" ? incomeTarget.plan : null}
            month={month}
            defaultTaxRate={defaultTaxRate}
            onCancel={() => setIncomeTarget(null)}
            onSaved={() => {
              setIncomeTarget(null);
              router.refresh();
            }}
          />
        ) : null}
      </Modal>

      <Modal
        open={deletingTrade !== null}
        title="Delete the planned trade?"
        description="The plan is removed; registered trades stay untouched."
        onClose={() => setDeletingTrade(null)}
        className="max-w-md"
      >
        <div className="space-y-4">
          <FormError message={tradeDeleteError} />
          <div className="flex justify-end gap-2">
            <Button onClick={() => setDeletingTrade(null)} disabled={tradeBusy}>
              Cancel
            </Button>
            <Button variant="danger" onClick={confirmTradeDelete} disabled={tradeBusy}>
              {tradeBusy ? "Deleting…" : "Delete plan"}
            </Button>
          </div>
        </div>
      </Modal>

      <Modal
        open={deletingIncome !== null}
        title="Delete the planned income?"
        description="The plan is removed; registered income stays untouched."
        onClose={() => setDeletingIncome(null)}
        className="max-w-md"
      >
        <div className="space-y-4">
          <FormError message={incomeDeleteError} />
          <div className="flex justify-end gap-2">
            <Button onClick={() => setDeletingIncome(null)} disabled={incomeBusy}>
              Cancel
            </Button>
            <Button variant="danger" onClick={confirmIncomeDelete} disabled={incomeBusy}>
              {incomeBusy ? "Deleting…" : "Delete income plan"}
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
