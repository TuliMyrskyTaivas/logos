"use client";

import { useRouter } from "next/navigation";
import { useCallback, useMemo, useState } from "react";

import { ApiError, type Asset, type AssetClassInfo, type AssetSortField } from "@/lib/types";
import { deleteResource } from "@/lib/client-api";
import type { PageSize, SortDirection } from "@/lib/pagination";

import { AssetForm } from "@/components/assets/asset-form";
import { AssetsTable } from "@/components/assets/assets-table";
import { Button } from "@/components/ui/button";
import { FormError } from "@/components/ui/field";
import { Modal } from "@/components/ui/modal";

type FormTarget = { kind: "create" } | { kind: "edit"; asset: Asset };

export function AssetsView({
  assets,
  total,
  classes,
  lockedAssetIds,
  page,
  pageSize,
  sizeFromUrl,
  search,
  classId,
  showZero,
  sortBy,
  sortDir,
}: {
  assets: Asset[];
  total: number;
  classes: readonly AssetClassInfo[];
  lockedAssetIds: readonly number[];
  page: number;
  pageSize: PageSize;
  sizeFromUrl: boolean;
  search: string;
  classId: string;
  showZero: boolean;
  sortBy: AssetSortField;
  sortDir: SortDirection;
}) {
  const router = useRouter();
  const [target, setTarget] = useState<FormTarget | null>(null);
  const [deleting, setDeleting] = useState<Asset | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const locked = useMemo(() => new Set(lockedAssetIds), [lockedAssetIds]);
  const handleEdit = useCallback((asset: Asset) => {
    setTarget({ kind: "edit", asset });
  }, []);
  const handleDelete = useCallback((asset: Asset) => {
    setDeleteError(null);
    setDeleting(asset);
  }, []);

  function closeForm() {
    setTarget(null);
  }

  async function confirmDelete() {
    if (!deleting) return;
    setBusy(true);
    setDeleteError(null);
    try {
      await deleteResource(`/assets/${deleting.id}`);
      setDeleting(null);
      router.refresh();
    } catch (caught) {
      setDeleteError(caught instanceof ApiError ? caught.detail : "Could not delete the position.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Positions</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {total} position{total === 1 ? "" : "s"}; quantity and average price follow
            the registered trades.
          </p>
        </div>
        <Button variant="primary" onClick={() => setTarget({ kind: "create" })}>
          New position
        </Button>
      </header>

      <AssetsTable
        assets={assets}
        total={total}
        classes={classes}
        lockedAssetIds={locked}
        page={page}
        pageSize={pageSize}
        sizeFromUrl={sizeFromUrl}
        search={search}
        classId={classId}
        showZero={showZero}
        sortBy={sortBy}
        sortDir={sortDir}
        onEdit={handleEdit}
        onDelete={handleDelete}
      />

      <Modal
        open={target !== null}
        title={target?.kind === "edit" ? `Edit ${target.asset.name}` : "New position"}
        description="A position holds the units, its market identifiers and the fallback price. Metals also record the metal and how it is held: bullion, coin or paper metal. Coins record the weight of one coin in grams."
        onClose={closeForm}
      >
        {target ? (
          <AssetForm
            classes={classes}
            asset={target.kind === "edit" ? target.asset : null}
            locked={target.kind === "edit" && locked.has(target.asset.id)}
            onCancel={closeForm}
            onSaved={() => {
              closeForm();
              router.refresh();
            }}
          />
        ) : null}
      </Modal>

      <Modal
        open={deleting !== null}
        title={deleting ? `Delete ${deleting.name}?` : "Delete position"}
        description="The position and all of its trades are removed permanently."
        onClose={() => setDeleting(null)}
        className="max-w-md"
      >
        <div className="space-y-4">
          <FormError message={deleteError} />
          <div className="flex justify-end gap-2">
            <Button onClick={() => setDeleting(null)} disabled={busy}>
              Cancel
            </Button>
            <Button variant="danger" onClick={confirmDelete} disabled={busy}>
              {busy ? "Deleting…" : "Delete position"}
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
