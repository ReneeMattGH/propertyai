// Copied from the website (src/lib/workflow.ts). The website stays the source of truth for
// these states; keep the two in step when a state is added.
/**
 * Canonical Creston Labs workflow state & asset-path contract shared across:
 * - Client portal
 * - /ops internal operations portal
 * - /api/worker/* authenticated local PropertyAI worker API
 */

export const OPS_WORKFLOW_STATES = [
  "DRAFT",
  "PENDING_REVIEW",
  "CHANGES_REQUESTED",
  "REJECTED",
  "APPROVED_FOR_PROCESSING",
  "WORKER_CLAIMED",
  "PROCESSING",
  "NEEDS_SCALE_CONFIRMATION",
  "QUALITY_INSPECTION",
  "QA_FAILED",
  "PUBLISHED",
  "FAILED",
] as const;

export type OpsWorkflowState = (typeof OPS_WORKFLOW_STATES)[number];

export const OPS_STATE_LABELS: Record<OpsWorkflowState, string> = {
  DRAFT: "Draft",
  PENDING_REVIEW: "Pending Review",
  CHANGES_REQUESTED: "Changes Requested",
  REJECTED: "Rejected",
  APPROVED_FOR_PROCESSING: "Approved (Worker Queue)",
  WORKER_CLAIMED: "Claimed by Worker",
  PROCESSING: "Reconstructing",
  NEEDS_SCALE_CONFIRMATION: "Scale Confirmation Needed",
  QUALITY_INSPECTION: "Quality Inspection",
  QA_FAILED: "QA Rejected",
  PUBLISHED: "Published",
  FAILED: "Processing Failed",
};

export interface WorkerAssetManifest {
  runId: string;
  workerId?: string;
  generatedAt?: string;
  glbPath: string;
  collisionPath: string;
  roomGraphPath?: string | null;
  houseModelPath?: string | null;
  furniturePath?: string | null;
  metadataPath?: string | null;
  validationReportPath?: string | null;
  documentManifestPath?: string | null;
  floorPlanDebugPath?: string | null;
}

/**
 * A dimension the engine proposed but has not proven. Nothing is built from it
 * until a human confirms it, at which point the confirmed values move into
 * approvedWidthMeters/approvedLengthMeters.
 */
export interface ScaleProposal {
  widthMeters?: number | null;
  lengthMeters?: number | null;
  storey?: number | null;
  file?: string | null;
  source?: string | null;
  reason?: string | null;
  message?: string | null;
  receivedAt?: string | null;
}

/** Provenance for the dimensions that authorised geometry. */
export interface ScaleConfirmation {
  source: "client" | "operations";
  by?: string | null;
  email?: string | null;
  at?: string | null;
  widthMeters?: number | null;
  lengthMeters?: number | null;
  floorToFloorMeters?: number | null;
  numFloors?: number | null;
}

export interface OpsMetadata {
  workflowState: OpsWorkflowState;
  submittedAt?: string | null;
  reviewedBy?: string | null;
  reviewedByEmail?: string | null;
  reviewedAt?: string | null;
  decisionNotes?: string | null;
  rejectionReason?: string | null;
  approvedWidthMeters?: number | null;
  approvedLengthMeters?: number | null;
  approvedFurnishingStyle?: string | null;
  approvedNumFloors?: number | null;
  approvedFloorToFloorMeters?: number | null;
  approvedFinishPreset?: Record<string, unknown> | null;
  furnishingVariant?: number | null;
  scaleProposal?: ScaleProposal | null;
  scaleConfirmation?: ScaleConfirmation | null;
  workerId?: string | null;
  runId?: string | null;
  attemptCount?: number;
  leaseExpiresAt?: string | null;
  lastHeartbeatAt?: string | null;
  workerStage?: string | null;
  workerStageLabel?: string | null;
  workerProgress?: number;
  workerMessage?: string | null;
  workerError?: string | null;
  workerLogs?: string[];
  validationReport?: Record<string, unknown> | null;
  assetManifest?: WorkerAssetManifest | null;
  qaReviewedBy?: string | null;
  qaReviewedByEmail?: string | null;
  qaReviewedAt?: string | null;
  qaNotes?: string | null;
  publishedBy?: string | null;
  publishedByEmail?: string | null;
  publishedAt?: string | null;
}

export const WORKER_STANDARD_FILES = [
  "scene.glb",
  "collision.json",
  "room_graph.json",
  "house_model.json",
  "furniture.json",
  "metadata.json",
  "validation_report.json",
  "document_manifest.json",
  "floor_plan_debug.png",
] as const;

export function workerAssetPath(projectId: string, runId: string, filename: string): string {
  const safeFile = filename.replace(/[^a-zA-Z0-9._-]/g, "_");
  return `${projectId}/worker/${runId}/${safeFile}`;
}

export function inferInitialOpsState(projectStatus: unknown): OpsWorkflowState {
  switch (projectStatus) {
    case "SUBMITTED":
      return "PENDING_REVIEW";
    case "REVIEWING":
      return "APPROVED_FOR_PROCESSING";
    case "ASSETS_RECEIVED":
      return "WORKER_CLAIMED";
    case "PROCESSING":
      return "PROCESSING";
    case "INTERNAL_REVIEW":
      return "QUALITY_INSPECTION";
    case "CLIENT_REVIEW":
    case "COMPLETED":
      return "PUBLISHED";
    case "REJECTED":
      return "REJECTED";
    case "REVISION_REQUESTED":
      return "CHANGES_REQUESTED";
    default:
      return "DRAFT";
  }
}

export function extractOpsMetadata(
  visualizationScope: unknown,
  projectStatus?: unknown,
): OpsMetadata {
  const scope =
    visualizationScope && typeof visualizationScope === "object"
      ? (visualizationScope as Record<string, unknown>)
      : {};
  const rawOps =
    scope.ops && typeof scope.ops === "object"
      ? (scope.ops as Record<string, unknown>)
      : {};

  const candidateState = String(rawOps.workflowState ?? "");
  const workflowState: OpsWorkflowState = (OPS_WORKFLOW_STATES as readonly string[]).includes(
    candidateState,
  )
    ? (candidateState as OpsWorkflowState)
    : inferInitialOpsState(projectStatus);

  return {
    ...(rawOps as Partial<OpsMetadata>),
    workflowState,
    attemptCount: typeof rawOps.attemptCount === "number" ? rawOps.attemptCount : 0,
    workerProgress: typeof rawOps.workerProgress === "number" ? rawOps.workerProgress : 0,
    workerLogs: Array.isArray(rawOps.workerLogs)
      ? rawOps.workerLogs.map(String).slice(-40)
      : [],
  };
}

export function mergeOpsMetadata(
  visualizationScope: unknown,
  patch: Partial<OpsMetadata>,
  projectStatus?: unknown,
): Record<string, unknown> {
  const base =
    visualizationScope && typeof visualizationScope === "object"
      ? { ...(visualizationScope as Record<string, unknown>) }
      : {};
  const current = extractOpsMetadata(base, projectStatus);
  const next: OpsMetadata = {
    ...current,
    ...patch,
  };
  if (Array.isArray(next.workerLogs) && next.workerLogs.length > 40) {
    next.workerLogs = next.workerLogs.slice(-40);
  }
  base.ops = next;
  return base;
}

export function isWorkerClaimable(
  projectStatus: unknown,
  visualizationScope: unknown,
  nowMs = Date.now(),
): boolean {
  const ops = extractOpsMetadata(visualizationScope, projectStatus);
  // Strictly requires explicit manual founder approval before worker processing.
  // Legacy rows without ops.workflowState === 'APPROVED_FOR_PROCESSING' are never auto-processed.
  const scope =
    visualizationScope && typeof visualizationScope === "object"
      ? (visualizationScope as Record<string, unknown>)
      : {};
  const rawOps =
    scope.ops && typeof scope.ops === "object"
      ? (scope.ops as Record<string, unknown>)
      : null;

  if (!rawOps) return false;
  // A job paused for scale confirmation must never be re-claimed on the same
  // unconfirmed dimensions; a human has to supply verified values first.
  if (ops.workflowState === "NEEDS_SCALE_CONFIRMATION") return false;
  if (ops.workflowState === "APPROVED_FOR_PROCESSING") {
    return true;
  }
  if (
    (ops.workflowState === "WORKER_CLAIMED" || ops.workflowState === "PROCESSING") &&
    ops.leaseExpiresAt
  ) {
    const expiresMs = Date.parse(ops.leaseExpiresAt);
    return Number.isFinite(expiresMs) && expiresMs <= nowMs;
  }
  return false;
}
