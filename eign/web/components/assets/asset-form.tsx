"use client";

import { useState, type FormEvent } from "react";

import { ApiError, type Asset, type AssetClassInfo, type AssetUnit, type MetalForm } from "@/lib/types";
import { patchJson, postJson } from "@/lib/client-api";
import { METAL_CLASS, METAL_FORMS, METAL_FORM_LABELS, metalUnit } from "@/lib/metal";

import { Button } from "@/components/ui/button";
import { Field, FormError, Input, Select } from "@/components/ui/field";

const UNITS: AssetUnit[] = ["share", "bond", "unit", "RUB", "g", "oz"];

type FormState = {
  assetClassId: string;
  name: string;
  ticker: string;
  isin: string;
  metalCode: string;
  metalForm: MetalForm;
  coinWeight: string;
  unit: AssetUnit;
  currency: string;
  quantity: string;
  avgPurchasePrice: string;
  currentPrice: string;
  custodian: string;
};

function initialState(asset: Asset | null): FormState {
  return {
    assetClassId: asset ? String(asset.assetClassId) : "",
    name: asset?.name ?? "",
    ticker: asset?.ticker ?? "",
    isin: asset?.isin ?? "",
    metalCode: asset?.metalCode ?? "",
    metalForm: asset?.metalForm ?? "BULLION",
    coinWeight: asset?.coinWeight != null ? String(asset.coinWeight) : "",
    unit: asset?.unit ?? "share",
    currency: asset?.currency ?? "RUB",
    quantity: asset ? String(asset.quantity) : "0",
    avgPurchasePrice: asset?.avgPurchasePrice != null ? String(asset.avgPurchasePrice) : "",
    currentPrice: asset?.currentPrice != null ? String(asset.currentPrice) : "",
    custodian: asset?.custodian ?? "",
  };
}

function text(value: string): string | null {
  const trimmed = value.trim();
  return trimmed === "" ? null : trimmed;
}

function numberOrNull(value: string): number | null {
  const trimmed = value.trim();
  if (trimmed === "") return null;
  const parsed = Number(trimmed.replace(",", "."));
  return Number.isFinite(parsed) ? parsed : null;
}

export function AssetForm({
  classes,
  asset,
  locked,
  onSaved,
  onCancel,
}: {
  classes: readonly AssetClassInfo[];
  asset: Asset | null;
  /** True when the position already has trades, so quantity is derived. */
  locked: boolean;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const [form, setForm] = useState<FormState>(() => initialState(asset));
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const selectedClass = classes.find((item) => String(item.id) === form.assetClassId);
  const isMetal = selectedClass?.code === METAL_CLASS;
  const isCash = selectedClass?.code === "CASH";
  const isCoin = isMetal && form.metalForm === "COIN";
  const isPaperMetal = isMetal && form.metalForm === "PAPER";
  const metalUnitValue = metalUnit(form.metalForm);
  const quantityHint = isMetal
    ? isCoin
      ? "Number of coins."
      : "Quantity in grams."
    : undefined;
  const namePlaceholder = !isMetal
    ? "SBER"
    : isPaperMetal
      ? "GLDRUB_TOM"
      : isCoin
        ? "Георгий Победоносец"
        : "Золото 100 г";

  function update<K extends keyof FormState>(key: K, value: FormState[K]) {
    setForm((previous) => ({ ...previous, [key]: value }));
  }

  function handleClassChange(value: string) {
    const nextClass = classes.find((item) => String(item.id) === value);
    setForm((previous) => {
      if (nextClass?.code === "CASH") {
        return {
          ...previous,
          assetClassId: value,
          unit: previous.currency || "RUB",
          ticker: "",
          isin: "",
        };
      }
      if (nextClass?.code !== METAL_CLASS) {
        return { ...previous, assetClassId: value };
      }
      const nextForm = previous.metalForm || "BULLION";
      return {
        ...previous,
        assetClassId: value,
        metalCode: previous.metalCode || "XAU",
        metalForm: nextForm,
        unit: metalUnit(nextForm),
        currency: "RUB",
        isin: "",
        ticker: nextForm === "PAPER" ? previous.ticker : "",
      };
    });
  }

  function handleMetalFormChange(value: MetalForm) {
    setForm((previous) => ({
      ...previous,
      metalForm: value,
      unit: metalUnit(value),
      currency: "RUB",
      ticker: value === "PAPER" ? previous.ticker : "",
    }));
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);

    const assetClassId = Number(form.assetClassId);
    if (!Number.isInteger(assetClassId) || assetClassId <= 0) {
      setError("Choose an asset class.");
      return;
    }
    const name = form.name.trim();
    if (!name) {
      setError("Name is required.");
      return;
    }
    const currency = form.currency.trim().toUpperCase();
    if (!isMetal && !/^[A-Z]{3}$/.test(currency)) {
      setError("Currency must be a three-letter code, for example RUB or USD.");
      return;
    }
    if (isMetal) {
      if (!text(form.metalCode)) {
        setError("Metal code is required for a METAL position, for example XAU.");
        return;
      }
      if (isPaperMetal && !text(form.ticker)) {
        setError("Exchange ticker is required for paper metal, for example GLDRUB_TOM.");
        return;
      }
      if (isCoin) {
        const weight = numberOrNull(form.coinWeight);
        if (weight === null || weight <= 0) {
          setError("Coin weight is required for a coin, for example 7.78 g.");
          return;
        }
      }
    }

    const quantity = numberOrNull(form.quantity);
    const avgPurchasePrice = numberOrNull(form.avgPurchasePrice);
    const currentPrice = numberOrNull(form.currentPrice);
    const coinWeight = numberOrNull(form.coinWeight);
    if (quantity !== null && quantity < 0) {
      setError("Quantity cannot be negative.");
      return;
    }
    if ((avgPurchasePrice ?? 0) < 0 || (currentPrice ?? 0) < 0) {
      setError("Prices cannot be negative.");
      return;
    }

    const ticker = text(form.ticker);
    const payload = {
      assetClassId,
      name,
      unit: isMetal ? metalUnitValue : isCash ? currency : form.unit,
      currency: isMetal ? "RUB" : currency,
      ticker: isMetal ? (isPaperMetal ? ticker?.toUpperCase() ?? null : null) : ticker,
      isin: isMetal ? null : text(form.isin),
      metalCode: isMetal ? text(form.metalCode)?.toUpperCase() ?? null : null,
      metalForm: isMetal ? form.metalForm : null,
      coinWeight: isCoin ? coinWeight : null,
      currentPrice,
      custodian: text(form.custodian),
      ...(locked ? {} : { quantity: quantity ?? 0, avgPurchasePrice }),
    };

    setSaving(true);
    try {
      if (asset) {
        await patchJson(`/assets/${asset.id}`, payload);
      } else {
        await postJson("/assets", payload);
      }
      onSaved();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.detail : "Could not save the position.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-4">
      <FormError message={error} />

      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Name" htmlFor="asset-name">
          <Input
            id="asset-name"
            value={form.name}
            onChange={(event) => update("name", event.target.value)}
            placeholder={namePlaceholder}
            // eslint-disable-next-line jsx-a11y/no-autofocus
            autoFocus
          />
        </Field>
        <Field label="Asset class" htmlFor="asset-class">
          <Select
            id="asset-class"
            value={form.assetClassId}
            onChange={(event) => handleClassChange(event.target.value)}
          >
            <option value="">Choose…</option>
            {classes.map((item) => (
              <option key={item.id} value={item.id}>
                {item.code} — {item.name}
              </option>
            ))}
          </Select>
        </Field>
        {isMetal ? (
          <>
            <Field label="Metal" htmlFor="asset-metal" hint="XAU (gold), XAG (silver), XPT, XPD.">
              <Input
                id="asset-metal"
                value={form.metalCode}
                onChange={(event) => update("metalCode", event.target.value.toUpperCase())}
              />
            </Field>
            <Field
              label="Asset type"
              htmlFor="asset-metal-form"
              hint="Determines how the market quote is matched."
            >
              <Select
                id="asset-metal-form"
                value={form.metalForm}
                onChange={(event) =>
                  handleMetalFormChange(event.target.value as MetalForm)
                }
              >
                {METAL_FORMS.map((metalForm) => (
                  <option key={metalForm} value={metalForm}>
                    {METAL_FORM_LABELS[metalForm]}
                  </option>
                ))}
              </Select>
            </Field>
            {isCoin ? (
              <Field
                label="Coin weight, g"
                htmlFor="asset-coin-weight"
                hint="Weight of one coin in grams, for example 7.78."
              >
                <Input
                  id="asset-coin-weight"
                  value={form.coinWeight}
                  onChange={(event) => update("coinWeight", event.target.value)}
                  inputMode="decimal"
                  placeholder="7.78"
                />
              </Field>
            ) : null}
            {isPaperMetal ? (
              <Field
                label="Exchange ticker"
                htmlFor="asset-ticker"
                hint="MOEX ticker, for example GLDRUB_TOM."
              >
                <Input
                  id="asset-ticker"
                  value={form.ticker}
                  onChange={(event) => update("ticker", event.target.value.toUpperCase())}
                />
              </Field>
            ) : null}
          </>
        ) : (
          <>
            {!isCash ? (
              <>
                <Field label="Ticker" htmlFor="asset-ticker" hint="Used to fetch MOEX quotes.">
                  <Input
                    id="asset-ticker"
                    value={form.ticker}
                    onChange={(event) => update("ticker", event.target.value)}
                  />
                </Field>
                <Field label="ISIN" htmlFor="asset-isin" hint="Optional, searched on MOEX first.">
                  <Input
                    id="asset-isin"
                    value={form.isin}
                    onChange={(event) => update("isin", event.target.value)}
                  />
                </Field>
                <Field label="Unit" htmlFor="asset-unit">
                  <Select
                    id="asset-unit"
                    value={form.unit}
                    onChange={(event) => update("unit", event.target.value as AssetUnit)}
                  >
                    {UNITS.map((unit) => (
                      <option key={unit} value={unit}>
                        {unit}
                      </option>
                    ))}
                  </Select>
                </Field>
              </>
            ) : null}
            <Field
              label="Currency"
              htmlFor="asset-currency"
              hint={isCash ? "Also used as the cash unit; one CASH position per broker and currency." : undefined}
            >
              <Input
                id="asset-currency"
                value={form.currency}
                onChange={(event) => {
                  const value = event.target.value.toUpperCase();
                  setForm((previous) => ({
                    ...previous,
                    currency: value,
                    ...(isCash ? { unit: value } : {}),
                  }));
                }}
                maxLength={3}
              />
            </Field>
          </>
        )}
        <Field
          label="Quantity"
          htmlFor="asset-quantity"
          hint={locked ? "Derived from trades and cannot be edited." : quantityHint}
        >
          <Input
            id="asset-quantity"
            value={form.quantity}
            onChange={(event) => update("quantity", event.target.value)}
            inputMode="decimal"
            disabled={locked}
          />
        </Field>
        <Field
          label="Average purchase price"
          htmlFor="asset-avg"
          hint={locked ? "Derived from trades and cannot be edited." : undefined}
        >
          <Input
            id="asset-avg"
            value={form.avgPurchasePrice}
            onChange={(event) => update("avgPurchasePrice", event.target.value)}
            inputMode="decimal"
            disabled={locked}
          />
        </Field>
        <Field label="Current price" htmlFor="asset-price" hint="Used when no market quote exists.">
          <Input
            id="asset-price"
            value={form.currentPrice}
            onChange={(event) => update("currentPrice", event.target.value)}
            inputMode="decimal"
          />
        </Field>
        <Field label="Custodian" htmlFor="asset-custodian">
          <Input
            id="asset-custodian"
            value={form.custodian}
            onChange={(event) => update("custodian", event.target.value)}
          />
        </Field>
      </div>

      <div className="flex justify-end gap-2">
        <Button onClick={onCancel} disabled={saving}>
          Cancel
        </Button>
        <Button type="submit" variant="primary" disabled={saving}>
          {saving ? "Saving…" : asset ? "Save changes" : "Create position"}
        </Button>
      </div>
    </form>
  );
}
