import type { AssetUnit, MetalForm } from "./types";

export const METAL_CLASS = "METAL";

export const METAL_FORMS: readonly MetalForm[] = ["BULLION", "COIN", "PAPER"];

export const METAL_FORM_LABELS: Record<MetalForm, string> = {
  BULLION: "Bullion",
  COIN: "Coin",
  PAPER: "Paper metal",
};

export function metalFormLabel(form: string | null | undefined): string {
  if (form && form in METAL_FORM_LABELS) {
    return METAL_FORM_LABELS[form as MetalForm];
  }
  return METAL_FORM_LABELS.BULLION;
}

export function metalUnit(form: MetalForm): AssetUnit {
  return form === "COIN" ? "coin" : "g";
}
