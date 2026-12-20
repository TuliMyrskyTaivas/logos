"use client";

import { useState, type FormEvent } from "react";

import {
  ApiError,
  type Asset,
  type IncomePlan,
  type IncomeType,
  type PlanStatusInput,
} from "@/lib/types";
import { patchJson, postJson } from "@/lib/client-api";
import { formatMoney, formatPercent, formatQuantity } from "@/lib/format";
import { INCOME_TYPES, INCOME_TYPE_LABELS } from "@/lib/income";

import { Button } from "@/components/ui/button";
import { Field, FormError, Input, Select, Textarea } from "@/components/ui/field";

function numberOrNull(value: string): number | null {
  const trimmed = value.trim();
  if (trimmed === "") return null;
  const parsed = Number(trimmed.replace(",", "."));
  return Number.isFinite(parsed) ? parsed : null;
}

function percentFromRate(rate: number): string {
  return String(Math.round(rate * 10000) / 100);
}

export function IncomePlanForm({
  assets,
  plan,
  month,
  defaultTaxRate,
  onSaved,
  onCancel,
}: {
  assets: readonly Asset[];
  plan: IncomePlan | null;
  /** Month preselected when creating from the current view. */
  month: string;
  /** User's income tax rate from settings (0.13 = 13 %). */
  defaultTaxRate: number;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const [formMonth, setFormMonth] = useState(plan ? plan.month.slice(0, 7) : month);
  const [incomeType, setIncomeType] = useState<IncomeType>(plan?.incomeType ?? "dividend");
  const [assetId, setAssetId] = useState(plan ? String(plan.assetId) : "");
  const [currency, setCurrency] = useState(plan?.currency ?? "");
  const [amount, setAmount] = useState(plan ? String(plan.amountPerUnit) : "");
  const [taxRate, setTaxRate] = useState(
    percentFromRate(plan ? plan.taxRate : defaultTaxRate),
  );
  const [status, setStatus] = useState<PlanStatusInput>(
    plan?.status === "cancelled" ? "cancelled" : "planned",
  );
  const [note, setNote] = useState(plan?.note ?? "");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const selectedAsset = assets.find((asset) => String(asset.id) === assetId);
  const currencyCode = currency.trim().toUpperCase();
  const previewCurrency =
    currencyCode !== "" && /^[A-Z]{3}$/.test(currencyCode)
      ? currencyCode
      : selectedAsset?.currency ?? "RUB";
  const previewAmount = numberOrNull(amount);
  const previewTaxValue = numberOrNull(taxRate);
  const previewGross =
    selectedAsset && previewAmount !== null
      ? previewAmount * selectedAsset.quantity
      : null;
  const previewNet =
    previewGross !== null && previewTaxValue !== null
      ? previewGross * (1 - previewTaxValue / 100)
      : null;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);

    if (!/^\d{4}-\d{2}$/.test(formMonth)) {
      setError("Choose the month the income plan belongs to.");
      return;
    }
    if (!selectedAsset) {
      setError("Choose the position that pays the income.");
      return;
    }
    const parsedAmount = numberOrNull(amount);
    if (parsedAmount === null || parsedAmount <= 0) {
      setError("Planned income per unit must be greater than zero.");
      return;
    }
    const parsedTax = numberOrNull(taxRate);
    if (parsedTax === null || parsedTax < 0 || parsedTax > 100) {
      setError("Income tax rate must be between 0 and 100 %.");
      return;
    }
    const code = currency.trim().toUpperCase();
    if (code !== "" && !/^[A-Z]{3}$/.test(code)) {
      setError("Currency must be a three-letter code, for example RUB.");
      return;
    }

    const trimNote = note.trim() === "" ? null : note.trim();
    const payload = {
      month: `${formMonth}-01`,
      incomeType,
      assetId: Number(assetId),
      currency: code === "" ? null : code,
      amountPerUnit: parsedAmount,
      taxRate: parsedTax / 100,
      note: trimNote,
    };

    setSaving(true);
    try {
      if (plan) {
        await patchJson(`/income-plan/${plan.id}`, {
          ...payload,
          status,
        });
      } else {
        await postJson("/income-plan", payload);
      }
      onSaved();
    } catch (caught) {
      setError(
        caught instanceof ApiError ? caught.detail : "Could not save the income plan.",
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-4">
      <FormError message={error} />

      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Month" htmlFor="income-plan-month">
          <Input
            id="income-plan-month"
            type="month"
            value={formMonth}
            onChange={(event) => setFormMonth(event.target.value)}
            // eslint-disable-next-line jsx-a11y/no-autofocus
            autoFocus
          />
        </Field>
        <Field label="Type" htmlFor="income-plan-type">
          <Select
            id="income-plan-type"
            value={incomeType}
            onChange={(event) => setIncomeType(event.target.value as IncomeType)}
          >
            {INCOME_TYPES.map((type) => (
              <option key={type} value={type}>
                {INCOME_TYPE_LABELS[type]}
              </option>
            ))}
          </Select>
        </Field>
        <Field
          label="Position"
          htmlFor="income-plan-asset"
          hint="Only positions with a positive quantity can receive income."
        >
          <Select
            id="income-plan-asset"
            value={assetId}
            onChange={(event) => setAssetId(event.target.value)}
          >
            <option value="">Choose…</option>
            {assets.map((asset) => (
              <option key={asset.id} value={asset.id}>
                {asset.name} ({asset.assetClassCode}, {asset.currency})
              </option>
            ))}
          </Select>
        </Field>
        <Field
          label="Currency"
          htmlFor="income-plan-currency"
          hint={
            selectedAsset
              ? `Empty means ${selectedAsset.currency} (the position currency).`
              : "Empty means the position currency."
          }
        >
          <Input
            id="income-plan-currency"
            value={currency}
            onChange={(event) => setCurrency(event.target.value.toUpperCase())}
            maxLength={3}
            placeholder={selectedAsset?.currency ?? "RUB"}
          />
        </Field>
        <Field
          label="Planned amount per 1 unit"
          htmlFor="income-plan-amount"
          hint="Income per one security; total is calculated as amount × current position quantity."
        >
          <Input
            id="income-plan-amount"
            value={amount}
            onChange={(event) => setAmount(event.target.value)}
            inputMode="decimal"
          />
        </Field>
        <Field
          label="Income tax rate, %"
          htmlFor="income-plan-tax"
          hint="Defaults to your Settings; changing it applies only to this plan."
        >
          <Input
            id="income-plan-tax"
            value={taxRate}
            onChange={(event) => setTaxRate(event.target.value)}
            inputMode="decimal"
            placeholder="13"
          />
        </Field>
        {plan ? (
          <Field
            label="Status"
            htmlFor="income-plan-status"
            hint="Executed is set automatically when actual income reaches the target."
          >
            <Select
              id="income-plan-status"
              value={status}
              onChange={(event) => setStatus(event.target.value as PlanStatusInput)}
            >
              <option value="planned">Planned</option>
              <option value="cancelled">Cancelled</option>
            </Select>
          </Field>
        ) : null}
        <Field label="Note" htmlFor="income-plan-note" className="sm:col-span-2">
          <Textarea
            id="income-plan-note"
            value={note}
            onChange={(event) => setNote(event.target.value)}
            maxLength={512}
          />
        </Field>
      </div>

      {selectedAsset && previewGross !== null && previewNet !== null && previewTaxValue !== null ? (
        <p className="rounded-md border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
          {formatQuantity(selectedAsset.quantity)} units ×{" "}
          {formatMoney(previewAmount, previewCurrency)} ={" "}
          {formatMoney(previewGross, previewCurrency)} before tax;{" "}
          <span className="font-medium text-foreground">
            {formatMoney(previewNet, previewCurrency)} after {formatPercent(previewTaxValue / 100, 0)} tax
          </span>
          .
        </p>
      ) : null}

      <div className="flex justify-end gap-2">
        <Button onClick={onCancel} disabled={saving}>
          Cancel
        </Button>
        <Button type="submit" variant="primary" disabled={saving}>
          {saving ? "Saving…" : plan ? "Save changes" : "Add to plan"}
        </Button>
      </div>
    </form>
  );
}
