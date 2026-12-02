"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import QaWorldViewer from "@/components/admin/QaWorldViewer";
import { OpsCommercial } from "@/components/admin/OpsCommercial";
import { formatBytes, formatDate, formatRelative } from "@/lib/admin/format";
import { findPreset, useFinishPresets } from "@/lib/admin/catalogue";
import { portalFetch, WEBSITE_URL } from "@/lib/admin/portal";
import { OPS_STATE_LABELS, type OpsMetadata } from "@/lib/admin/workflow";
import { fetchIntakeForProject, type IntakeRequestSummary } from "@/lib/intake";

interface OpsProjectDetailResponse {
  ok: boolean;
  project: {
    id: string;
    name: string;
    type: string;
    location: string;
    status: string;
    plan_width_meters: number | null;
    plan_length_meters: number | null;
    furnishing_style: string | null;
    floors: number | null;
    submitted_at: string | null;
    created_at: string;
    updated_at: string;
    ops: OpsMetadata;
  };
  owner: {
    id: string;
    email: string;
    first_name: string;
    last_name: string;
    company_name: string;
    phone: string;
  } | null;
  company: { name: string; website: string } | null;
  sourceDocuments: Array<{
    id: string;
    name: string;
    category: string;
    kind: string;
    mime_type: string;
    size_bytes: number;
    storage_path: string;
    signedUrl: string | null;
  }>;
  artifactFiles: Array<{
    id: string;
    name: string;
    category: string;
    size_bytes: number;
    storage_path: string;
    signedUrl: string | null;
  }>;
  processingJob: {
    status: string;
    progress: number;
    current_stage_key: string | null;
    started_at: string | null;
    completed_at: string | null;
    error_message: string | null;
  } | null;
  world: {
    status: string;
    share_slug: string | null;
    world_url: string | null;
    glb_path: string | null;
  } | null;
  previewAssets: {
    glbUrl: string | null;
    collisionUrl: string | null;
    validationReportUrl: string | null;
    metadataUrl: string | null;
    roomGraphUrl: string | null;
    documentManifestUrl: string | null;
    floorPlanDebugUrl: string | null;
  };
  activity: Array<{
    id: string;
    message: string;
    event_type: string;
    created_at: string;
  }>;
}

export default function OpsProjectDetailPage() {
  const params = useParams<{ id: string }>();
  const projectId = typeof params?.id === "string" ? params.id : "";

  const [detail, setDetail] = useState<OpsProjectDetailResponse | null>(null);
  const [validationJson, setValidationJson] = useState<Record<string, unknown> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actionBusy, setActionBusy] = useState<string | null>(null);
  const [actionBanner, setActionBanner] = useState<string | null>(null);

  const [widthInput, setWidthInput] = useState("");
  const [lengthInput, setLengthInput] = useState("");
  const [floorsInput, setFloorsInput] = useState("1");
  const [floorHeightInput, setFloorHeightInput] = useState("");
  const [styleInput, setStyleInput] = useState("modern");
  const FINISH_PRESETS = useFinishPresets();
  const finishPreset = (id: string | null | undefined) => findPreset(FINISH_PRESETS, id);
  const [finishInput, setFinishInput] = useState<string>("");
  const [localCopy, setLocalCopy] = useState<IntakeRequestSummary | null | undefined>(undefined);
  const [decisionNotes, setDecisionNotes] = useState("");
  const [rejectionReason, setRejectionReason] = useState("");
  const [qaNotes, setQaNotes] = useState("");
  const [initializedInputs, setInitializedInputs] = useState(false);

  const fetchDetail = useCallback(async () => {
    if (!projectId) return;
    try {
      const res = await portalFetch(`/api/ops/projects/${encodeURIComponent(projectId)}`);
      const body = (await res.json()) as OpsProjectDetailResponse & { message?: string };
      if (!res.ok) {
        setError(body.message || "Could not load project.");
        return;
      }
      setDetail(body);
      setError(null);

      if (!initializedInputs) {
        setWidthInput(
          body.project.ops.approvedWidthMeters
            ? String(body.project.ops.approvedWidthMeters)
            : body.project.plan_width_meters
              ? String(body.project.plan_width_meters)
              : "",
        );
        setLengthInput(
          body.project.ops.approvedLengthMeters
            ? String(body.project.ops.approvedLengthMeters)
            : body.project.plan_length_meters
              ? String(body.project.plan_length_meters)
              : "",
        );
        setFloorsInput(String(body.project.ops.approvedNumFloors || body.project.floors || 1));
        setFloorHeightInput(
          body.project.ops.approvedFloorToFloorMeters
            ? String(body.project.ops.approvedFloorToFloorMeters)
            : "",
        );
        setStyleInput(
          body.project.ops.approvedFurnishingStyle || body.project.furnishing_style || "modern",
        );
        setInitializedInputs(true);
      }

      if (body.previewAssets.validationReportUrl) {
        fetch(body.previewAssets.validationReportUrl)
          .then((r) => (r.ok ? r.json() : null))
          .then((report) => {
            if (report && typeof report === "object") {
              setValidationJson(report as Record<string, unknown>);
            }
          })
          .catch(() => undefined);
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not load project.");
    } finally {
      setLoading(false);
    }
  }, [projectId, initializedInputs]);

  // The catalogue arrives separately: until the founder picks a finish, show the
  // approved one, else the one matching the requested style.
  const defaultFinish = (() => {
    if (!detail || FINISH_PRESETS.length === 0) return "";
    const ops = detail.project.ops;
    const approvedId =
      ops.approvedFinishPreset && typeof ops.approvedFinishPreset.id === "string"
        ? String(ops.approvedFinishPreset.id)
        : null;
    const style = ops.approvedFurnishingStyle || detail.project.furnishing_style || "modern";
    return approvedId ?? FINISH_PRESETS.find((preset) => preset.style === style)?.id ?? FINISH_PRESETS[0]?.id ?? "";
  })();
  const chosenFinish = finishInput || defaultFinish;

  // The engine's copy of this project's drawings, used by the model editor.
  useEffect(() => {
    if (!projectId) return;
    let active = true;
    const poll = () =>
      fetchIntakeForProject(projectId)
        .then((item) => active && setLocalCopy(item))
        .catch(() => active && setLocalCopy(null));
    void poll();
    const timer = window.setInterval(poll, 10000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [projectId]);

  useEffect(() => {
    const first = window.setTimeout(() => void fetchDetail(), 0);
    const timer = window.setInterval(() => void fetchDetail(), 6000);
    return () => {
      window.clearTimeout(first);
      window.clearInterval(timer);
    };
  }, [fetchDetail]);

  const callEndpoint = async (path: string, payload: Record<string, unknown>, label: string) => {
    setActionBusy(label);
    setActionBanner(null);
    setError(null);
    try {
      const res = await portalFetch(path, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      const body = (await res.json().catch(() => ({}))) as { message?: string };
      if (!res.ok) {
        throw new Error(body.message || "Operations action failed.");
      }
      setActionBanner(`${label} succeeded.`);
      await fetchDetail();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Action failed.");
    } finally {
      setActionBusy(null);
    }
  };

  if (loading) {
    return <p className="text-[13px] text-neutral-500">Loading project inspection view…</p>;
  }

  if (!detail) {
    return (
      <div className="rounded-[12px] border border-red-200 bg-red-50 p-5 text-[13px] text-red-800">
        {error || "Project could not be loaded."}
      </div>
    );
  }

  const { project, owner, sourceDocuments, artifactFiles, processingJob, world, previewAssets, activity } =
    detail;
  const ops = project.ops;
  const effectiveValidation = ops.validationReport || validationJson;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <Link href="/ops" className="font-mono text-[11px] uppercase tracking-[0.14em] text-[#1f5e44] hover:underline">
            ← All projects
          </Link>
          <h1 className="mt-2 font-serif text-[38px] leading-none text-[#171713]">{project.name}</h1>
          <p className="mt-2 text-[12px] text-neutral-600">
            ID: <span className="font-mono">{project.id}</span> · Client:{" "}
            <span className="font-medium text-[#171713]">{owner?.email ?? "—"}</span> (
            {owner?.company_name || "No company"}) · Type: {project.type}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <span className="rounded-full border border-black/[0.12] bg-white px-3 py-1 font-mono text-[11px] font-medium text-[#171713]">
            DB: {project.status}
          </span>
          <span className="rounded-full bg-[#1f5e44] px-3 py-1 font-mono text-[11px] font-medium text-white">
            {OPS_STATE_LABELS[ops.workflowState] ?? ops.workflowState}
          </span>
        </div>
      </div>

      {error && (
        <div className="rounded-[10px] border border-red-200 bg-red-50 px-4 py-3 text-[12px] text-red-800">
          {error}
        </div>
      )}
      {actionBanner && (
        <div className="rounded-[10px] border border-emerald-200 bg-emerald-50 px-4 py-3 text-[12px] text-emerald-900">
          {actionBanner}
        </div>
      )}

      {/* Row 1: Submitted Documents + Manual Review Approval Gate */}
      <div className="grid gap-6 lg:grid-cols-[1.1fr_0.9fr]">
        <section className="rounded-[14px] border border-black/[0.08] bg-white p-5 shadow-sm">
          <h2 className="font-serif text-[24px] leading-none text-[#171713]">
            1. Submitted Architectural Documents ({sourceDocuments.length})
          </h2>
          <p className="mt-1.5 text-[11.5px] text-neutral-500">
            Inspect uploaded PDFs, floor plans, elevations, and reference sheets before approving worker execution.
          </p>

          <div className="mt-4 space-y-3">
            {sourceDocuments.length === 0 ? (
              <p className="text-[12px] text-neutral-500">No source documents uploaded yet.</p>
            ) : (
              sourceDocuments.map((doc) => {
                const isImage = doc.mime_type.startsWith("image/") || /\.(png|jpe?g|webp)$/i.test(doc.name);
                return (
                  <div key={doc.id} className="rounded-[10px] border border-black/[0.08] p-3.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0">
                        <p className="truncate text-[12.5px] font-semibold text-[#171713]">
                          {doc.name}
                        </p>
                        <p className="font-mono text-[10.5px] text-neutral-500">
                          {doc.category} · {doc.kind} · {formatBytes(doc.size_bytes)}
                        </p>
                      </div>
                      {doc.signedUrl && (
                        <a
                          href={doc.signedUrl}
                          target="_blank"
                          rel="noreferrer"
                          className="rounded-[7px] border border-black/[0.12] px-3 py-1.5 text-[11px] font-medium text-[#1f5e44] hover:bg-neutral-50"
                        >
                          Open Document ↗
                        </a>
                      )}
                    </div>
                    {isImage && doc.signedUrl && (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img
                        src={doc.signedUrl}
                        alt={doc.name}
                        className="mt-3 max-h-[260px] w-full rounded-[8px] border border-black/[0.06] bg-neutral-50 object-contain"
                      />
                    )}
                  </div>
                );
              })
            )}
          </div>
        </section>

        <section className="rounded-[14px] border border-black/[0.08] bg-white p-5 shadow-sm">
          <h2 className="font-serif text-[24px] leading-none text-[#171713]">
            2. Intake Review &amp; Manual Approval
          </h2>
          <p className="mt-1.5 text-[11.5px] text-neutral-500">
            Submissions never process automatically. Verify scale parameters and explicitly approve for the local PropertyAI worker.
          </p>

          {ops.scaleProposal && (
            <div className="mt-4 rounded-[10px] border border-amber-300 bg-amber-50 p-3.5">
              <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-amber-900">
                Reconstruction paused — scale confirmation required
              </p>
              <p className="mt-1.5 text-[11.5px] leading-5 text-amber-900">
                {ops.scaleProposal.message ||
                  "The drawings did not state a verifiable scale, so no geometry was built."}
              </p>
              <p className="mt-1 font-mono text-[10.5px] text-amber-800">
                {ops.scaleProposal.file ? `Sheet: ${ops.scaleProposal.file}` : "No source sheet"}
                {ops.scaleProposal.storey !== null && ops.scaleProposal.storey !== undefined
                  ? ` · storey ${Number(ops.scaleProposal.storey) + 1}`
                  : ""}
                {ops.scaleProposal.reason ? ` · ${ops.scaleProposal.reason}` : ""}
              </p>
              {ops.scaleProposal.widthMeters && ops.scaleProposal.lengthMeters ? (
                <div className="mt-2.5 flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      setWidthInput(String(ops.scaleProposal?.widthMeters ?? ""));
                      setLengthInput(String(ops.scaleProposal?.lengthMeters ?? ""));
                    }}
                    className="rounded-[7px] border border-amber-400 bg-white px-3 py-1.5 text-[11px] font-medium text-amber-900 hover:bg-amber-100"
                  >
                    Use drawing dimensions ({ops.scaleProposal.widthMeters} m ×{" "}
                    {ops.scaleProposal.lengthMeters} m)
                  </button>
                  <span className="text-[10.5px] text-amber-800">
                    Proposed by the drawing, not yet verified.
                  </span>
                </div>
              ) : null}
            </div>
          )}

          <div className="mt-4 grid grid-cols-2 gap-3">
            <div>
              <label className="block text-[10px] uppercase tracking-[0.12em] text-neutral-500">
                Width (m)
              </label>
              <input
                type="number"
                step="0.1"
                value={widthInput}
                onChange={(e) => setWidthInput(e.target.value)}
                placeholder="Auto / PDF"
                className="mt-1 h-9 w-full rounded-[7px] border border-black/[0.12] px-2.5 text-[12.5px]"
              />
            </div>
            <div>
              <label className="block text-[10px] uppercase tracking-[0.12em] text-neutral-500">
                Length (m)
              </label>
              <input
                type="number"
                step="0.1"
                value={lengthInput}
                onChange={(e) => setLengthInput(e.target.value)}
                placeholder="Auto / PDF"
                className="mt-1 h-9 w-full rounded-[7px] border border-black/[0.12] px-2.5 text-[12.5px]"
              />
            </div>
            <div>
              <label className="block text-[10px] uppercase tracking-[0.12em] text-neutral-500">
                Floors
              </label>
              <input
                type="number"
                min={1}
                max={8}
                value={floorsInput}
                onChange={(e) => setFloorsInput(e.target.value)}
                className="mt-1 h-9 w-full rounded-[7px] border border-black/[0.12] px-2.5 text-[12.5px]"
              />
            </div>
            <div>
              <label className="block text-[10px] uppercase tracking-[0.12em] text-neutral-500">
                Storey Height (m)
              </label>
              <input
                type="number"
                step="0.05"
                min={2.2}
                max={6}
                value={floorHeightInput}
                onChange={(e) => setFloorHeightInput(e.target.value)}
                placeholder="Engine default 2.8"
                className="mt-1 h-9 w-full rounded-[7px] border border-black/[0.12] px-2.5 text-[12.5px]"
              />
            </div>
            <div className="col-span-2">
              <label className="block text-[10px] uppercase tracking-[0.12em] text-neutral-500">
                Finish &amp; furnishing package
              </label>
              <select
                value={chosenFinish}
                onChange={(e) => {
                  setFinishInput(e.target.value);
                  const preset = finishPreset(e.target.value);
                  if (preset) setStyleInput(preset.style);
                }}
                className="mt-1 h-9 w-full rounded-[7px] border border-black/[0.12] bg-white px-2.5 text-[12.5px]"
              >
                {FINISH_PRESETS.length === 0 && <option value="">Loading finishes…</option>}
                {FINISH_PRESETS.map((preset) => (
                  <option key={preset.id} value={preset.id}>
                    {preset.label} · {preset.style_label}
                  </option>
                ))}
              </select>
              <p className="mt-1 text-[10.5px] text-neutral-500">
                {finishPreset(chosenFinish)?.description ??
                  "Every option is rendered by the reconstruction engine."}
              </p>
            </div>
          </div>

          <div className="mt-3">
            <label className="block text-[10px] uppercase tracking-[0.12em] text-neutral-500">
              Internal Review Notes
            </label>
            <input
              value={decisionNotes}
              onChange={(e) => setDecisionNotes(e.target.value)}
              placeholder="Optional note for worker run"
              className="mt-1 h-9 w-full rounded-[7px] border border-black/[0.12] px-2.5 text-[12.5px]"
            />
          </div>

          <button
            type="button"
            disabled={actionBusy !== null}
            onClick={() =>
              void callEndpoint(
                `/api/ops/projects/${encodeURIComponent(project.id)}/decision`,
                {
                  action: "approve",
                  planWidthMeters: widthInput.trim() ? Number(widthInput) : null,
                  planLengthMeters: lengthInput.trim() ? Number(lengthInput) : null,
                  floors: Number(floorsInput) || 1,
                  floorToFloorMeters: floorHeightInput.trim()
                    ? Number(floorHeightInput)
                    : null,
                  furnishingStyle: finishPreset(chosenFinish)?.style ?? styleInput,
                  finishPreset: chosenFinish ? { id: chosenFinish } : null,
                  notes: decisionNotes,
                  forceRequeue: ops.workflowState === "FAILED",
                },
                "Approve for Worker",
              )
            }
            className="mt-4 w-full rounded-[9px] bg-[#1f5e44] py-2.5 text-[11.5px] font-semibold uppercase tracking-[0.12em] text-white hover:bg-[#174d37] disabled:opacity-60"
          >
            {actionBusy === "Approve for Worker"
              ? "Approving…"
              : ops.workflowState === "APPROVED_FOR_PROCESSING"
                ? "Re-save Approved Config"
                : "Approve for PropertyAI Worker"}
          </button>

          <div className="mt-5 border-t border-black/[0.08] pt-4">
            <label className="block text-[10px] uppercase tracking-[0.12em] text-red-700">
              Rejection / Revision Feedback (sent to client)
            </label>
            <textarea
              rows={2}
              value={rejectionReason}
              onChange={(e) => setRejectionReason(e.target.value)}
              placeholder="Explain missing scale dimensions, unreadable PDF pages, or required corrections…"
              className="mt-1 w-full rounded-[7px] border border-black/[0.12] p-2.5 text-[12px]"
            />
            <div className="mt-2.5 flex flex-wrap gap-2">
              <button
                type="button"
                disabled={actionBusy !== null || !rejectionReason.trim()}
                onClick={() =>
                  void callEndpoint(
                    `/api/ops/projects/${encodeURIComponent(project.id)}/decision`,
                    { action: "request_changes", reason: rejectionReason.trim() },
                    "Request Changes",
                  )
                }
                className="rounded-[8px] border border-amber-300 bg-amber-50 px-3 py-1.5 text-[11px] font-medium text-amber-900 hover:bg-amber-100 disabled:opacity-50"
              >
                Request Revisions
              </button>
              <button
                type="button"
                disabled={actionBusy !== null || !rejectionReason.trim()}
                onClick={() =>
                  void callEndpoint(
                    `/api/ops/projects/${encodeURIComponent(project.id)}/decision`,
                    { action: "reject", reason: rejectionReason.trim() },
                    "Reject Project",
                  )
                }
                className="rounded-[8px] border border-red-300 bg-red-50 px-3 py-1.5 text-[11px] font-medium text-red-800 hover:bg-red-100 disabled:opacity-50"
              >
                Reject Submission
              </button>
            </div>
          </div>
        </section>
      </div>

      <OpsCommercial projectId={projectId} />

      <section className="rounded-[14px] border border-black/[0.08] bg-white p-5 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="font-serif text-[22px] leading-none text-[#171713]">Model editor (optional)</h2>
            <p className="mt-1.5 text-[11.5px] text-neutral-500">
              After approval the worker builds the model by itself. Use the editor only to confirm a scale the
              drawing does not state, fix room types, or rebuild by hand.
            </p>
            <p className="mt-1.5 font-mono text-[11px] text-neutral-600">
              {localCopy === undefined
                ? "Checking the engine…"
                : localCopy === null
                  ? "Drawings not on this machine yet. They arrive within a few seconds of submission while the backend runs."
                  : `Drawings on this machine: ${localCopy.plans_ready ? "ready" : "not stored"} · editor status: ${localCopy.status}${
                      localCopy.updated_at ? ` · updated ${formatRelative(new Date(localCopy.updated_at))}` : ""
                    }`}
            </p>
          </div>
          {localCopy ? (
            <Link
              href={`/requests?request=${encodeURIComponent(localCopy.request_id)}`}
              className="rounded-[8px] border border-black/[0.15] bg-white px-3.5 py-2 text-[11.5px] font-medium text-[#171713] hover:bg-neutral-50"
            >
              Open in model editor
            </Link>
          ) : null}
        </div>
      </section>

      {/* Row 2: Worker Telemetry & Logs */}
      <section className="rounded-[14px] border border-black/[0.08] bg-white p-5 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="font-serif text-[24px] leading-none text-[#171713]">
              3. Local PropertyAI Worker Execution &amp; Logs
            </h2>
            <p className="mt-1 text-[11.5px] text-neutral-500">
              Worker ID: <span className="font-mono">{ops.workerId || "unassigned"}</span> · Run ID:{" "}
              <span className="font-mono">{ops.runId || "—"}</span> · Attempts:{" "}
              <span className="font-mono">{ops.attemptCount ?? 0}</span>
            </p>
          </div>
          <div className="flex items-center gap-3">
            <span className="font-mono text-[12px] font-semibold text-[#1f5e44]">
              {ops.workerProgress ?? processingJob?.progress ?? 0}%
            </span>
          </div>
        </div>

        <div className="mt-3 h-2 w-full overflow-hidden rounded-full bg-neutral-200">
          <div
            className="h-full bg-[#1f5e44] transition-all duration-300"
            style={{ width: `${ops.workerProgress ?? processingJob?.progress ?? 0}%` }}
          />
        </div>
        <p className="mt-2 font-mono text-[11px] text-neutral-600">
          Stage: {ops.workerStageLabel || processingJob?.current_stage_key || "Waiting"}
          {ops.lastHeartbeatAt ? ` · Last heartbeat: ${formatDate(new Date(ops.lastHeartbeatAt))}` : ""}
        </p>

        {(ops.workerError || processingJob?.error_message) && (
          <div className="mt-3 rounded-[8px] border border-red-200 bg-red-50 px-3.5 py-2.5 font-mono text-[11px] text-red-800">
            {ops.workerError || processingJob?.error_message}
          </div>
        )}

        <div className="mt-4 grid gap-4 lg:grid-cols-2">
          <div>
            <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-500">
              Worker Logs
            </p>
            <pre className="mt-1.5 max-h-[220px] overflow-auto rounded-[10px] bg-[#121614] p-3 font-mono text-[11px] leading-5 text-emerald-100">
              {(ops.workerLogs && ops.workerLogs.length > 0
                ? ops.workerLogs.join("\n")
                : "No worker run logs yet.")}
            </pre>
          </div>
          <div>
            <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-500">
              Audit Activity Log
            </p>
            <div className="mt-1.5 max-h-[220px] overflow-auto rounded-[10px] border border-black/[0.08] divide-y divide-black/[0.05]">
              {activity.length === 0 ? (
                <p className="p-3 text-[11.5px] text-neutral-500">No events logged.</p>
              ) : (
                activity.map((item) => (
                  <div key={item.id} className="px-3 py-2 text-[11.5px]">
                    <p className="text-[#171713]">{item.message}</p>
                    <p className="font-mono text-[10px] text-neutral-400">
                      {item.event_type} · {formatDate(new Date(item.created_at))}
                    </p>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      </section>

      {/* Row 3: Quality Inspection & Publication Gate */}
      <section className="rounded-[14px] border border-black/[0.08] bg-white p-5 shadow-sm">
        <h2 className="font-serif text-[24px] leading-none text-[#171713]">
          4. Quality Inspection &amp; Publication Gate
        </h2>
        {ops.workflowState === "PUBLISHED" && (
          <p className="mt-1 text-[11.5px] text-emerald-800">
            Published. The client sees it under Projects on{" "}
            <a href={`${WEBSITE_URL}/projects/${encodeURIComponent(project.id)}`} target="_blank" rel="noreferrer" className="underline">
              the website
            </a>
            .
          </p>
        )}
        <p className="mt-1.5 text-[11.5px] text-neutral-500">
          Inspect the reconstructed 3D GLB scene and automated geometry validation report before releasing to the client dashboard.
        </p>

        <div className="mt-4 grid gap-6 lg:grid-cols-[1.2fr_0.8fr]">
          <div>
            <div className="relative aspect-[16/9] overflow-hidden rounded-[12px] border border-black/[0.08] bg-black">
              {previewAssets.glbUrl ? (
                <QaWorldViewer
                  glbUrl={previewAssets.glbUrl}
                  collisionUrl={previewAssets.collisionUrl}
                  className="h-full w-full"
                />
              ) : (
                <div className="flex h-full items-center justify-center text-[12px] text-white/60">
                  No GLB asset staged for QA inspection yet.
                </div>
              )}
            </div>

            {previewAssets.floorPlanDebugUrl && (
              <div className="mt-4">
                <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-500">
                  Reconstruction Debug Overlay
                </p>
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src={previewAssets.floorPlanDebugUrl}
                  alt="Floor plan reconstruction debug"
                  className="mt-1.5 max-h-[260px] rounded-[8px] border border-black/[0.08] bg-neutral-50 object-contain"
                />
              </div>
            )}
          </div>

          <div className="space-y-4">
            <div className="rounded-[10px] border border-black/[0.08] bg-neutral-50 p-3.5">
              <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-500">
                Validation Report &amp; World State
              </p>
              <p className="mt-1 font-mono text-[11px] text-[#171713]">
                World status: {world?.status ?? "none"} · GLB: {world?.glb_path ?? "—"}
              </p>
              <pre className="mt-2 max-h-[200px] overflow-auto rounded-[8px] bg-white p-2.5 font-mono text-[10.5px] text-neutral-800 border border-black/[0.06]">
                {effectiveValidation
                  ? JSON.stringify(effectiveValidation, null, 2)
                  : "Waiting for worker validation_report.json"}
              </pre>
            </div>

            {artifactFiles.length > 0 && (
              <div className="rounded-[10px] border border-black/[0.08] p-3.5">
                <p className="text-[10px] uppercase tracking-[0.14em] text-neutral-500">
                  Stored Output Artifacts
                </p>
                <ul className="mt-2 space-y-1 font-mono text-[11px]">
                  {artifactFiles.map((f) => (
                    <li key={f.id} className="flex items-center justify-between gap-2">
                      <span className="truncate text-neutral-700">{f.name}</span>
                      {f.signedUrl && (
                        <a
                          href={f.signedUrl}
                          target="_blank"
                          rel="noreferrer"
                          className="shrink-0 text-[#1f5e44] hover:underline"
                        >
                          Download
                        </a>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            <div>
              <label className="block text-[10px] uppercase tracking-[0.12em] text-neutral-500">
                QA Inspection Notes
              </label>
              <textarea
                rows={2}
                value={qaNotes}
                onChange={(e) => setQaNotes(e.target.value)}
                placeholder="Notes recorded for QA pass or failure…"
                className="mt-1 w-full rounded-[7px] border border-black/[0.12] p-2.5 text-[12px]"
              />
            </div>

            <div className="flex flex-wrap gap-2.5">
              <button
                type="button"
                disabled={actionBusy !== null || !previewAssets.glbUrl}
                onClick={() =>
                  void callEndpoint(
                    `/api/ops/projects/${encodeURIComponent(project.id)}/publish`,
                    { action: "publish", notes: qaNotes },
                    "Publish to Client",
                  )
                }
                className="rounded-[9px] bg-[#1f5e44] px-4 py-2.5 text-[11.5px] font-semibold uppercase tracking-[0.12em] text-white hover:bg-[#174d37] disabled:opacity-50"
              >
                {actionBusy === "Publish to Client" ? "Publishing…" : "Approve & Publish"}
              </button>

              <button
                type="button"
                disabled={actionBusy !== null}
                onClick={() =>
                  void callEndpoint(
                    `/api/ops/projects/${encodeURIComponent(project.id)}/publish`,
                    { action: "requeue", notes: qaNotes || "Re-queued after QA inspection" },
                    "Re-queue Worker",
                  )
                }
                className="rounded-[9px] border border-black/[0.15] bg-white px-3.5 py-2 text-[11px] font-medium text-[#171713] hover:bg-neutral-50 disabled:opacity-50"
              >
                Re-queue Worker
              </button>

              <button
                type="button"
                disabled={actionBusy !== null}
                onClick={() =>
                  void callEndpoint(
                    `/api/ops/projects/${encodeURIComponent(project.id)}/publish`,
                    {
                      action: "reject_output",
                      notes: qaNotes || "Output failed QA; please upload clearer architectural plans.",
                    },
                    "Reject Output",
                  )
                }
                className="rounded-[9px] border border-red-300 bg-red-50 px-3.5 py-2 text-[11px] font-medium text-red-800 hover:bg-red-100 disabled:opacity-50"
              >
                Fail QA &amp; Return to Client
              </button>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
