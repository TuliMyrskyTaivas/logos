"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { apiRequest } from "@/lib/client-api";
import { describeError, type PriceRefreshResult } from "@/lib/types";

export function RefreshButton() {
  const router = useRouter();
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function handleClick() {
    setPending(true);
    setMessage(null);
    setError(null);
    try {
      const result = await apiRequest<PriceRefreshResult>("/prices/refresh", {
        method: "POST",
      });
      const parts: string[] = [];
      if (result.stored > 0) parts.push(`updated ${result.stored}`);
      if (result.skippedManual > 0) parts.push(`manual kept ${result.skippedManual}`);
      if (result.failed > 0) parts.push(`failed ${result.failed}`);
      setMessage(parts.length > 0 ? `Prices: ${parts.join(", ")}` : "No MOEX prices updated");
      router.refresh();
    } catch (err) {
      setError(describeError(err));
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="flex items-center gap-2">
      {error ? (
        <span className="text-xs text-negative">{error}</span>
      ) : message ? (
        <span className="text-xs text-muted-foreground">{message}</span>
      ) : null}
      <button
        type="button"
        onClick={handleClick}
        disabled={pending}
        className="rounded-md border border-border bg-card px-3 py-1.5 text-sm font-medium text-foreground transition-colors hover:bg-muted disabled:opacity-60"
      >
        {pending ? "Refreshing…" : "Refresh"}
      </button>
    </div>
  );
}
