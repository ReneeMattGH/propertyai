"use client";

import React, { useCallback, useEffect, useState } from "react";
import { formatMoney } from "@/lib/admin/format";
import { portalFetch } from "@/lib/admin/portal";

interface QuoteRow {
  id: string;
  version: number;
  currency: string;
  status: string;
  total_cents: number;
  deposit_cents: number;
  basis: { payable?: boolean; blockers?: string[] };
  created_at: string;
}

interface InvoiceRow {
  id: string;
  kind: string;
  status: string;
  currency: string;
  amount_cents: number;
  paid_at: string | null;
}

/**
 * Staff view of the commercial side of a project: issued quotations, the
 * blockers that stop one being payable, and invoice/payment status.
 */
export function OpsCommercial({ projectId }: { projectId: string }) {
  const [quotes, setQuotes] = useState<QuoteRow[]>([]);
  const [invoices, setInvoices] = useState<InvoiceRow[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const response = await portalFetch(`/api/ops/projects/${encodeURIComponent(projectId)}/quote`);
    const payload = (await response.json()) as {
      quotes?: QuoteRow[];
      invoices?: InvoiceRow[];
      message?: string;
    };
    if (!response.ok) throw new Error(payload.message ?? "Could not load quotes.");
    return { quotes: payload.quotes ?? [], invoices: payload.invoices ?? [] };
  }, [projectId]);

  useEffect(() => {
    let active = true;
    void load()
      .then((next) => {
        if (!active) return;
        setQuotes(next.quotes);
        setInvoices(next.invoices);
      })
      .catch((caught: unknown) => {
        if (active) setError(caught instanceof Error ? caught.message : "Could not load quotes.");
      });
    return () => {
      active = false;
    };
  }, [load]);

  const issue = async () => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const response = await portalFetch(`/api/ops/projects/${encodeURIComponent(projectId)}/quote`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      const payload = (await response.json()) as {
        message?: string;
        provisional?: boolean;
        quote?: QuoteRow;
      };
      if (!response.ok) throw new Error(payload.message ?? "The quote could not be issued.");
      setMessage(
        payload.provisional
          ? payload.message ??
              "A draft quotation was recorded. It is not payable until the rate card and dimensions are approved."
          : `Quotation v${payload.quote?.version ?? ""} issued.`,
      );
      const next = await load();
      setQuotes(next.quotes);
      setInvoices(next.invoices);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "The quote could not be issued.");
    } finally {
      setBusy(false);
    }
  };

  const latest = quotes[0] ?? null;

  return (
    <section className="rounded-[16px] border border-black/[0.08] bg-white shadow-sm">
      <div className="flex items-center justify-between border-b border-black/[0.06] px-5 py-4">
        <h3 className="font-accent text-[21px] leading-none text-[#171713]">Commercial</h3>
        <button
          type="button"
          onClick={() => void issue()}
          disabled={busy}
          className="rounded-[7px] bg-[#1f5e44] px-3 py-1.5 font-body text-[9px] uppercase tracking-[0.1em] text-white disabled:opacity-50"
        >
          {busy ? "Working…" : "Issue quotation"}
        </button>
      </div>
      <div className="px-5 py-4">
        {latest ? (
          <dl className="space-y-1.5">
            <div className="flex justify-between font-body text-[11.5px] text-[#3f3b33]">
              <dt>Latest quotation</dt>
              <dd>
                v{latest.version} · {latest.status} · {formatMoney(latest.total_cents, latest.currency)}
              </dd>
            </div>
            <div className="flex justify-between font-body text-[11.5px] text-[#3f3b33]">
              <dt>Deposit</dt>
              <dd>{formatMoney(latest.deposit_cents, latest.currency)}</dd>
            </div>
            <div className="flex justify-between font-body text-[11.5px]">
              <dt className="text-[#3f3b33]">Payable</dt>
              <dd className={latest.basis?.payable ? "text-[#1f5e44]" : "text-[#8a5a2f]"}>
                {latest.basis?.payable ? "Yes" : "No — draft only"}
              </dd>
            </div>
            {(latest.basis?.blockers ?? []).map((blocker) => (
              <p key={blocker} className="font-body text-[10.5px] leading-5 text-[#8a5a2f]">
                {blocker}
              </p>
            ))}
          </dl>
        ) : (
          <p className="font-body text-[11.5px] text-neutral-500">No quotation issued yet.</p>
        )}

        {invoices.length > 0 && (
          <ul className="mt-3 space-y-1 border-t border-black/[0.06] pt-3">
            {invoices.map((invoice) => (
              <li key={invoice.id} className="flex justify-between font-body text-[11px] text-[#3f3b33]">
                <span>
                  {invoice.kind} · {invoice.status}
                </span>
                <span className="tabular-nums">{formatMoney(invoice.amount_cents, invoice.currency)}</span>
              </li>
            ))}
          </ul>
        )}
        {message && <p className="mt-3 font-body text-[10.5px] leading-5 text-[#1f5e44]">{message}</p>}
        {error && <p className="mt-3 font-body text-[10.5px] leading-5 text-[#a3422a]">{error}</p>}
      </div>
    </section>
  );
}
