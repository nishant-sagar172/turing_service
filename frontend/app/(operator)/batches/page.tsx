"use client";

import { useEffect, useState, useCallback } from "react";
import Link from "next/link";
import { adminApi } from "@/lib/adminApi";
import type { BatchStats, ClientAgent, ClientSummary } from "@/lib/types";

function pct(v: number) { return `${(v * 100).toFixed(1)}%`; }
function statusClass(s: string | null) {
  if (!s) return "warn";
  if (s === "completed") return "ok";
  if (["failed", "stopped", "deleted"].includes(s)) return "err";
  return "warn";
}

export default function BatchesPage() {
  const [clients, setClients] = useState<ClientSummary[]>([]);
  const [clientId, setClientId] = useState("");
  const [adminAgents, setAdminAgents] = useState<ClientAgent[]>([]);
  const [adminAgentId, setAdminAgentId] = useState("");

  useEffect(() => {
    adminApi.listClients("active").then(setClients).catch(() => {});
  }, []);

  useEffect(() => {
    setAdminAgents([]);
    setAdminAgentId("");
    setBatches(null);
    if (!clientId) return;
    adminApi.getClientAgents(clientId).then(setAdminAgents).catch(() => {});
  }, [clientId]);

  // Batch list
  const [batches, setBatches] = useState<BatchStats[] | null>(null);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState<string | null>(null);

  const loadBatches = useCallback(() => {
    if (!clientId) return;
    setListLoading(true);
    setListError(null);
    adminApi
      .getClientAnalyticsByBatch(clientId, { agent_id: adminAgentId || undefined })
      .then(setBatches)
      .catch((e: unknown) => setListError(e instanceof Error ? e.message : "Failed to load batches"))
      .finally(() => setListLoading(false));
  }, [clientId, adminAgentId]);

  const detailHref = (voiceBatchId: string) =>
    `/batches/${encodeURIComponent(voiceBatchId)}?client=${clientId}`;

  return (
    <div className="page-enter">
      <h1>Batches</h1>
      <p className="subtitle">View call batches and their run details.</p>

      <div className="card">
        <h2>Select client</h2>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "flex-end" }}>
          <div style={{ flex: "2 1 200px" }}>
            <label>Client</label>
            <select value={clientId} onChange={(e) => setClientId(e.target.value)}>
              <option value="">— Select a client —</option>
              {clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          <div style={{ flex: "2 1 200px" }}>
            <label>Agent</label>
            <select value={adminAgentId} onChange={(e) => setAdminAgentId(e.target.value)} disabled={!clientId}>
              <option value="">All agents</option>
              {adminAgents.filter((a) => a.enabled).map((a) => (
                <option key={a.voice_agent_id} value={a.voice_agent_id}>
                  {a.display_name || a.agent_name || a.voice_agent_id}
                </option>
              ))}
            </select>
          </div>
          <div style={{ marginBottom: 14 }}>
            <button onClick={loadBatches} disabled={!clientId || listLoading}>
              {listLoading ? <><span className="spinner" />Loading…</> : "Load batches"}
            </button>
          </div>
        </div>
      </div>

      {/* Batch list */}
      <div className="card">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 16 }}>
          <h2 style={{ margin: 0 }}>
            {clientId
              ? `Batches — ${clients.find(c => c.id === clientId)?.name ?? clientId.slice(0, 8)}`
              : "Batches"}
          </h2>
          <button className="secondary" onClick={loadBatches} disabled={listLoading || !clientId}>
            {listLoading ? <><span className="spinner" />Loading…</> : "Refresh"}
          </button>
        </div>

        {!clientId && (
          <div className="empty-state">Select a client above to view their batches.</div>
        )}

        {listError && <div className="error-box">{listError}</div>}

        {listLoading && !batches && (
          <div>
            {[0, 1, 2].map(i => (
              <div key={i} style={{ display: "flex", gap: 12, marginBottom: 12 }}>
                <div className="skeleton skeleton-row" style={{ flex: 2, height: 18 }} />
                <div className="skeleton skeleton-row" style={{ flex: 1, height: 18 }} />
                <div className="skeleton skeleton-row" style={{ flex: 1, height: 18 }} />
              </div>
            ))}
          </div>
        )}

        {batches && batches.length === 0 && (
          <div className="empty-state">No batch runs yet.</div>
        )}

        {batches && batches.length > 0 && (
          <div style={{ overflowX: "auto" }}>
            <table>
              <thead>
                <tr>
                  <th>Batch ID</th>
                  <th>Status</th>
                  <th>Total</th>
                  <th>Connected</th>
                  <th>Rate</th>
                  <th>Converted</th>
                  <th>Escalation</th>
                  <th>Scheduled</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {batches.map((b) => (
                  <tr key={b.batch_id}>
                    <td style={{ fontFamily: "ui-monospace, monospace", fontSize: 11 }}>
                      {b.batch_id ? `${b.batch_id.slice(0, 16)}…` : "—"}
                    </td>
                    <td>
                      <span className={`badge ${statusClass(b.batch_status)}`}>{b.batch_status ?? "—"}</span>
                    </td>
                    <td>{b.call_volume.total}</td>
                    <td>{b.call_volume.connected}</td>
                    <td>{pct(b.call_volume.connection_rate)}</td>
                    <td>{b.outcomes.analyzed_count > 0 ? ((b.outcomes.by_disposition_status["Booking"]?.count ?? 0) + (b.outcomes.by_disposition_status["Visited"]?.count ?? 0)) : "—"}</td>
                    <td>{b.outcomes.analyzed_count > 0 ? (b.outcomes.by_disposition_status["Escalation"]?.count ?? 0) : "—"}</td>
                    <td className="muted" style={{ fontSize: 12 }}>{b.scheduled_at ? b.scheduled_at.slice(0, 16) : "—"}</td>
                    <td>
                      {b.batch_id && (
                        <Link href={detailHref(b.batch_id)}>
                          <button className="secondary" style={{ padding: "4px 10px", fontSize: 12 }}>Details</button>
                        </Link>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
