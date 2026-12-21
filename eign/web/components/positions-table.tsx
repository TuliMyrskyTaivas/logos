import type { PortfolioPosition } from "@/lib/types";
import {
  formatDate,
  formatMoney,
  formatPercent,
  formatQuantity,
  formatSignedMoney,
  isFiniteNumber,
} from "@/lib/format";
import { toneClass, toneOf, unpricedReasonLabel } from "@/lib/metrics";

import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeaderCell,
  TableRow,
} from "@/components/ui/table";

function ReturnCell({
  amount,
  ratio,
  currency,
}: {
  amount: number | null | undefined;
  ratio: number | null | undefined;
  currency: string;
}) {
  if (!isFiniteNumber(amount) && !isFiniteNumber(ratio)) {
    return <span className="text-muted-foreground">—</span>;
  }
  return (
    <>
      <div className={toneClass(toneOf(ratio))}>{formatSignedMoney(amount, currency)}</div>
      <div className="text-xs text-muted-foreground">{formatPercent(ratio)}</div>
    </>
  );
}

export function PositionsTable({
  positions,
  totalValue,
  currency,
}: {
  positions: readonly PortfolioPosition[];
  totalValue: number;
  currency: string;
}) {
  if (positions.length === 0) {
    return (
      <p className="text-sm text-muted-foreground">
        No positions yet. Register a first position through the API to start tracking the portfolio.
      </p>
    );
  }

  return (
    <Table>
      <TableHead>
        <TableRow>
          <TableHeaderCell>Position</TableHeaderCell>
          <TableHeaderCell className="text-right">Quantity</TableHeaderCell>
          <TableHeaderCell className="text-right">Avg price</TableHeaderCell>
          <TableHeaderCell className="text-right">Price</TableHeaderCell>
          <TableHeaderCell>As of</TableHeaderCell>
          <TableHeaderCell className="text-right">Value, {currency}</TableHeaderCell>
          <TableHeaderCell className="text-right">Weight</TableHeaderCell>
          <TableHeaderCell className="text-right">Full return</TableHeaderCell>
          <TableHeaderCell className="text-right">Realized return</TableHeaderCell>
        </TableRow>
      </TableHead>
      <TableBody>
        {positions.map((position) => {
          const weight =
            totalValue > 0 && typeof position.valueBase === "number"
              ? position.valueBase / totalValue
              : null;
          const meta = [
            position.assetClassCode,
            position.currency,
            ...(position.custodians ?? []),
          ].join(" · ");
          return (
            <TableRow key={position.assetIds.join("-")}>
              <TableCell>
                <div className="font-medium">{position.name}</div>
                <div className="text-xs text-muted-foreground">{meta}</div>
              </TableCell>
              <TableCell className="text-right">{formatQuantity(position.quantity)}</TableCell>
              <TableCell className="text-right">
                {formatMoney(position.avgPurchasePrice, position.currency)}
              </TableCell>
              <TableCell className="text-right">
                {position.priced ? (
                  formatMoney(position.price, position.priceCurrency ?? position.currency)
                ) : (
                  <span className="text-xs text-negative">{unpricedReasonLabel(position.unpricedReason)}</span>
                )}
              </TableCell>
              <TableCell className="text-xs text-muted-foreground">
                {position.priced
                  ? `${formatDate(position.priceDate)} · ${position.priceSource ?? "manual"}`
                  : "—"}
              </TableCell>
              <TableCell className="text-right">{formatMoney(position.valueBase, currency)}</TableCell>
              <TableCell className="text-right">{formatPercent(weight)}</TableCell>
              <TableCell className="text-right">
                <ReturnCell
                  amount={position.fullReturnBase}
                  ratio={position.fullReturn}
                  currency={currency}
                />
              </TableCell>
              <TableCell className="text-right">
                <ReturnCell
                  amount={position.realizedReturnBase}
                  ratio={position.realizedReturn}
                  currency={currency}
                />
              </TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}
