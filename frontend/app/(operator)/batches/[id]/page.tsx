"use client";

import { useEffect, useState, useCallback, Suspense } from "react";
import { useParams, useSearchParams } from "next/navigation";
import Link from "next/link";
import { adminApi } from "@/lib/adminApi";
import AudioPlayer from "@/components/AudioPlayer";
import CallDetailDrawer from "@/components/CallDetailDrawer";
import type {
  AnalyticsOverview,
  CallListItem,
  CallListResponse,
  ClientBatchSummary,
} from "@/lib/types";

import {
  DISPOSITION_ORDER,
  dispositionColor,
  orderedDispositions,
  outcomeColor,
  outcomeLabel,
} from "@/lib/outcomes";

const URGENCY_LEVELS = ["low", "medium", "high"] as const;
const URGENCY_COLORS: Record<string, string> = {
  low: "var(--muted)", medium: "var(--amber)", high: "var(--red)",
};

function pct(v: number) { return `${(v * 100).toFixed(1)}%`; }
function dur(s: number | null) {
  if (s == null) return "—";
  const m = Math.floor(s / 60);
  return m ? `${m}m ${(s % 60).toFixed(0)}s` : `${s.toFixed(1)}s`;
}
function costFmt(v: number | null) { return v == null ? "—" : `$${v.toFixed(4)}`; }
function statusClass(s: string) {
  if (s === "completed") return "ok";
  if (["failed", "stopped", "deleted", "error", "cancelled", "canceled", "busy", "no-answer", "balance-low"].includes(s)) return "err";
  return "warn";
}

function OutcomeBadge({ outcome }: { outcome: string | null }) {
  if (!outcome) return <span className="muted">—</span>;
  const color = outcomeColor(outcome);
  return (
    <span style={{
      display: "inline-block", padding: "2px 8px", borderRadius: 12, fontSize: 11,
      background: `color-mix(in srgb, ${color} 15%, transparent)`,
      border: `1px solid color-mix(in srgb, ${color} 35%, transparent)`,
      color,
    }}>
      {outcomeLabel(outcome)}
    </span>
  );
}

function UrgencyBadge({ urgency }: { urgency: string | null }) {
  if (!urgency) return <span className="muted">—</span>;
  const color = URGENCY_COLORS[urgency] ?? "var(--muted)";
  return (
    <span style={{
      display: "inline-block", padding: "2px 8px", borderRadius: 12, fontSize: 11,
      background: `color-mix(in srgb, ${color} 15%, transparent)`,
      border: `1px solid color-mix(in srgb, ${color} 35%, transparent)`,
      color,
    }}>
      {urgency}
    </span>
  );
}

const PAGE_SIZE = 50;

function BatchDetailInner() {
  const params = useParams();
  const searchParams = useSearchParams();
  const voiceBatchId = decodeURIComponent(params.id as string);
  const clientId = searchParams.get("client") ?? "";

  const [batch, setBatch] = useState<ClientBatchSummary | null>(null);
  const [internalId, setInternalId] = useState<string | null>(null);

  const [overview, setOverview] = useState<AnalyticsOverview | null>(null);
  const [calls, setCalls] = useState<CallListItem[]>([]);
  const [callsTotal, setCallsTotal] = useState(0);
  const [callPage, setCallPage] = useState(1);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Call-list filters (this page only)
  const [dispositionFilter, setDispositionFilter] = useState("");
  const [urgencyFilter, setUrgencyFilter] = useState("");
  const [contactQuery, setContactQuery] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const [selectedCallId, setSelectedCallId] = useState<string | null>(null);

  const fetchCallsList = useCallback((iid: string, page: number): Promise<CallListResponse | null> => {
    const params = {
      batch_id: iid, page, page_size: PAGE_SIZE,
      disposition_status: dispositionFilter || undefined,
      urgency: urgencyFilter || undefined,
      q: appliedQuery || undefined,
    };
    return adminApi.listClientCalls(clientId, params).catch(() => null);
  }, [clientId, dispositionFilter, urgencyFilter, appliedQuery]);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      if (!clientId) throw new Error("Open this batch from the Batches page.");
      const batchList = await adminApi.listClientBatches(clientId);
      const found = batchList.find(b => b.voice_batch_id === voiceBatchId) ?? batchList[0] ?? null;
      setBatch(found);
      const iid = found?.id ?? null;
      setInternalId(iid);

      if (iid) {
        const [ov, callsData] = await Promise.all([
          adminApi.getClientAnalyticsOverview(clientId, { batch_id: iid }).catch(() => null),
          fetchCallsList(iid, 1),
        ]);
        setOverview(ov);
        if (callsData) {
          setCalls(callsData.items ?? []);
          setCallsTotal(callsData.total ?? 0);
          setCallPage(1);
        }
      }
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to load batch");
    } finally {
      setLoading(false);
    }
  }, [voiceBatchId, clientId, fetchCallsList]);

  const loadCallsPage = useCallback(async (p: number) => {
    if (!internalId) return;
    const data = await fetchCallsList(internalId, p);
    if (data) {
      setCalls(data.items ?? []);
      setCallsTotal(data.total ?? 0);
      setCallPage(p);
    }
  }, [internalId, fetchCallsList]);

  useEffect(() => { load(); }, [load]);

  // Re-fetch the calls table (only) when a filter changes — not on first mount.
  useEffect(() => {
    if (internalId) loadCallsPage(1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dispositionFilter, urgencyFilter, appliedQuery]);

  function applyContactSearch() {
    setAppliedQuery(contactQuery.trim());
  }

  const status = batch?.status ?? null;
  const agentId = batch?.agent_id ?? null;
  const scheduledAt = batch?.scheduled_at ?? null;
  const createdAt = batch?.created_at ?? null;

  const statusBadgeClass = !status ? "warn" : status === "completed" ? "ok" : ["failed","stopped","deleted"].includes(status) ? "err" : "warn";
  const pages = Math.ceil(callsTotal / PAGE_SIZE);

  const backHref = clientId ? `/batches?client=${clientId}` : "/batches";

  return (
    <div className="page-enter">
      <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 8 }}>
        <Link href={backHref}>
          <button className="secondary" style={{ padding: "4px 12px", fontSize: 13 }}>← Batches</button>
        </Link>
        <h1 style={{ margin: 0, fontSize: 22 }}>Batch detail</h1>
        {status && <span className={`badge ${statusBadgeClass}`}>{status}</span>}
      </div>
      <p className="subtitle" style={{ fontFamily: "ui-monospace, monospace", fontSize: 12 }}>{voiceBatchId}</p>

      {error && <div className="error-box">{error}</div>}

      {loading && (
        <div className="card">
          <div className="stat-grid">
            {[0,1,2,3].map(i => (
              <div key={i} className="stat-card">
                <div className="skeleton skeleton-row w-60" style={{ height: 11, marginBottom: 10 }} />
                <div className="skeleton skeleton-row w-40" style={{ height: 26 }} />
              </div>
            ))}
          </div>
        </div>
      )}

      {!loading && batch && (
        <>
          {/* Summary */}
          <div className="card">
            <h2>Summary</h2>
            <div className="stat-grid">
              {agentId && (
                <div className="stat-card">
                  <div className="stat-label">Agent</div>
                  <div className="stat-value" style={{ fontSize: 12, wordBreak: "break-all" }}>{agentId}</div>
                </div>
              )}
              <div className="stat-card">
                <div className="stat-label">Contacts</div>
                <div className="stat-value">
                  {batch.total_count}
                </div>
              </div>
              <div className="stat-card">
                <div className="stat-label">Scheduled</div>
                <div className="stat-value" style={{ fontSize: 13 }}>{scheduledAt ? scheduledAt.slice(0, 16) : "—"}</div>
              </div>
              <div className="stat-card">
                <div className="stat-label">Created</div>
                <div className="stat-value" style={{ fontSize: 13 }}>
                  {createdAt ? String(createdAt).slice(0, 16) : "—"}
                </div>
              </div>
            </div>
          </div>

          {/* Call volume */}
          {overview && (
            <>
              <div className="card">
                <h2>Call volume</h2>
                <div className="stat-grid">
                  <div className="stat-card">
                    <div className="stat-label">Total</div>
                    <div className="stat-value">{overview.call_volume.total}</div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-label">Connected</div>
                    <div className="stat-value" style={{ color: "var(--green)" }}>{overview.call_volume.connected}</div>
                    <div className="stat-sub">completed</div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-label">Connection rate</div>
                    <div className="stat-value" style={{ color: "var(--green)" }}>{pct(overview.call_volume.connection_rate)}</div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-label">Not connected</div>
                    <div className="stat-value" style={{ color: "var(--red)" }}>{overview.call_volume.not_connected}</div>
                    <div className="stat-sub">no-answer · busy · failed</div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-label">Pending / running</div>
                    <div className="stat-value" style={{ color: overview.call_volume.pending > 0 ? "var(--amber)" : undefined }}>{overview.call_volume.pending}</div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-label">Avg duration</div>
                    <div className="stat-value">{dur(overview.duration.avg_seconds)}</div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-label">Total cost</div>
                    <div className="stat-value">{`$${overview.cost.total.toFixed(2)}`}</div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-label">Avg / connected</div>
                    <div className="stat-value">{costFmt(overview.cost.avg_per_connected)}</div>
                  </div>
                </div>
                {Object.keys(overview.not_connected_breakdown).length > 0 && (
                  <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginTop: 8 }}>
                    {Object.entries(overview.not_connected_breakdown).map(([k, v]) => (
                      <span key={k} className="muted" style={{ fontSize: 12 }}>
                        <strong style={{ color: "var(--text)" }}>{v}</strong> {k}
                      </span>
                    ))}
                  </div>
                )}
              </div>

              {/* Outcomes */}
              {overview.outcomes.analyzed_count > 0 && (
                <div className="card">
                  <h2>Outcome breakdown</h2>
                  <p className="muted" style={{ fontSize: 12, marginBottom: 16 }}>
                    {overview.outcomes.analyzed_count} analyzed · coverage {pct(overview.outcomes.coverage_pct)} of connected
                  </p>
                  {Object.keys(overview.outcomes.by_disposition_status).length === 0 && (
                    <p className="muted" style={{ fontSize: 12 }}>
                      No dispositions recorded — these calls were analysed before
                      the disposition rollout.
                    </p>
                  )}
                  {orderedDispositions(overview.outcomes.by_disposition_status).map(
                    ([status, entry]) => {
                      const color = dispositionColor(status);
                      return (
                        <div key={status} className="outcome-bar-row">
                          <span style={{ width: 110, fontSize: 12, color: "var(--text)", flexShrink: 0 }}>{status}</span>
                          <div className="outcome-bar-track">
                            <div className="outcome-bar-fill" style={{ width: pct(entry.pct_of_analyzed), background: color }} />
                          </div>
                          <span style={{ width: 50, fontSize: 12, color, textAlign: "right", flexShrink: 0 }}>{pct(entry.pct_of_analyzed)}</span>
                          <span className="muted" style={{ width: 40, fontSize: 12, textAlign: "right", flexShrink: 0 }}>{entry.count}</span>
                        </div>
                      );
                    },
                  )}
                </div>
              )}
            </>
          )}

          {/* Calls table */}
          <div className="card">
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 16 }}>
              <h2 style={{ margin: 0 }}>Calls ({callsTotal})</h2>
              {pages > 1 && (
                <div style={{ display: "flex", gap: 8, alignItems: "center", fontSize: 13 }}>
                  <button className="secondary" style={{ padding: "3px 10px" }} disabled={callPage <= 1} onClick={() => loadCallsPage(callPage - 1)}>Prev</button>
                  <span className="muted">Page {callPage} / {pages}</span>
                  <button className="secondary" style={{ padding: "3px 10px" }} disabled={callPage >= pages} onClick={() => loadCallsPage(callPage + 1)}>Next</button>
                </div>
              )}
            </div>

            <div style={{ display: "flex", flexWrap: "wrap", gap: 14, alignItems: "flex-end", marginBottom: 16 }}>
              <div>
                <label>Disposition</label>
                <select value={dispositionFilter} onChange={(e) => setDispositionFilter(e.target.value)}>
                  <option value="">All dispositions</option>
                  {DISPOSITION_ORDER.map((s) => <option key={s} value={s}>{s}</option>)}
                </select>
              </div>
              <div>
                <label>Urgency</label>
                <select value={urgencyFilter} onChange={(e) => setUrgencyFilter(e.target.value)}>
                  <option value="">All urgency</option>
                  {URGENCY_LEVELS.map((u) => <option key={u} value={u}>{u}</option>)}
                </select>
              </div>
              <div>
                <label>Patient number</label>
                <input
                  value={contactQuery}
                  onChange={(e) => setContactQuery(e.target.value)}
                  onKeyDown={(e) => { if (e.key === "Enter") applyContactSearch(); }}
                  placeholder="Search contact number…"
                />
              </div>
              <div style={{ flexShrink: 0, marginBottom: 14 }}>
                <button className="secondary" onClick={applyContactSearch}>Apply</button>
              </div>
            </div>

            {calls.length === 0 ? (
              <div className="empty-state">No call records yet — webhooks may still be processing.</div>
            ) : (
              <div style={{ overflowX: "auto" }}>
                <table>
                  <thead>
                    <tr>
                      <th>Contact</th>
                      <th>Status</th>
                      <th>Duration</th>
                      <th>Cost</th>
                      <th>Outcome</th>
                      <th>Urgency</th>
                      <th>Summary</th>
                      <th>Hangup reason</th>
                      <th>Recording</th>
                      <th>Created</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {calls.map((c) => (
                      <tr key={c.call_id}>
                        <td style={{ fontFamily: "ui-monospace, monospace", fontSize: 12 }}>{c.contact_number ?? "—"}</td>
                        <td><span className={`badge ${statusClass(c.status)}`}>{c.status}</span></td>
                        <td className="muted">{dur(c.duration)}</td>
                        <td className="muted">{costFmt(c.cost)}</td>
                        <td><OutcomeBadge outcome={c.analysis?.call_outcome ?? null} /></td>
                        <td><UrgencyBadge urgency={c.analysis?.urgency ?? null} /></td>
                        <td style={{ maxWidth: 220, fontSize: 12, color: "var(--text-muted)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={c.analysis?.summary ?? undefined}>
                          {c.analysis?.summary ?? <span className="muted">—</span>}
                        </td>
                        <td className="muted" style={{ fontSize: 12 }}>{c.hangup_reason ?? "—"}</td>
                        <td>
                          {c.recording_url
                            ? <AudioPlayer url={c.recording_url} />
                            : <span className="muted">—</span>}
                        </td>
                        <td className="muted" style={{ fontSize: 12 }}>{c.created_at.slice(0, 16)}</td>
                        <td>
                          {c.call_id && (
                            <button className="secondary" style={{ fontSize: 12, padding: "3px 10px" }}
                              onClick={() => setSelectedCallId(c.call_id!)}>
                              Details
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}

      {selectedCallId && (
        <CallDetailDrawer
          clientId={clientId}
          callId={selectedCallId}
          onClose={() => setSelectedCallId(null)}
        />
      )}
    </div>
  );
}

export default function BatchDetailPage() {
  return (
    <Suspense fallback={<div className="page-enter"><div className="card"><p className="muted">Loading…</p></div></div>}>
      <BatchDetailInner />
    </Suspense>
  );
}
