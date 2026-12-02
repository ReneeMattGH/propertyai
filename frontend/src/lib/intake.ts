import { RECONSTRUCTION_URL, errorMessage } from './reconstruction'

export interface IntakeBuild {
  job_id: string
  style: string
  num_floors: number
  known_width_meters: number | null
  known_length_meters: number | null
  scale_verified: boolean
  started_at: string
}

export interface IntakeFile {
  file_id: string
  name: string
  category: string
  kind: string
  mime_type: string
  size_bytes: number
  stored: boolean
  stored_path: string | null
  sha256: string | null
  error: string | null
  url: string
}

export interface IntakeClient {
  id?: string
  email?: string
  firstName?: string
  lastName?: string
  name?: string
  phone?: string
}

export interface IntakeProject {
  id?: string
  name?: string
  developer?: string
  location?: string
  type?: string
  developmentStage?: string
  buildings?: number
  floors?: number
  units?: number
  unitTypes?: string[]
  interiorStyle?: string
  exteriorStyle?: string
  planWidthMeters?: number | string | null
  planLengthMeters?: number | string | null
  furnishingStyle?: string
  materials?: string
  landscape?: string
  lighting?: string
  referenceProjects?: string
}

export interface IntakeDelivery {
  sent_at: string
  portal_http_status: number
  response: Record<string, unknown>
}

export interface IntakeReview {
  workflowState: string | null
  label: string
  approved: boolean
  reviewedAt?: string | null
  reviewedByEmail?: string | null
}

export interface IntakeRequestSummary {
  request_id: string
  project_id: string
  received_at: string
  updated_at: string
  status: string
  project_name: string
  client: { email: string; name: string }
  company_name: string
  submitted_at: string | null
  review: IntakeReview
  plan_count: number
  plans_ready: boolean
  file_count: number
  build: IntakeBuild | null
  delivery: IntakeDelivery | null
  issues: string[]
}

export interface IntakeRequestDetail extends Omit<IntakeRequestSummary, 'client' | 'submitted_at'> {
  files: IntakeFile[]
  project: IntakeProject
  company: { id: string; name: string; website: string; details: string } | null
  client: IntakeClient
  submitted_at: string | null
}

export interface IntakeList {
  total: number
  counts: Record<string, number>
  requests: IntakeRequestSummary[]
}

export interface BuildOverrides {
  style?: string
  num_floors?: number
  known_width?: number | null
  known_length?: number | null
}

const intakePath = (suffix = ''): string => `${RECONSTRUCTION_URL}/intake/requests${suffix}`

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, { cache: 'no-store', ...init })
  if (!response.ok) {
    throw new Error(await errorMessage(response))
  }
  return response.json() as Promise<T>
}

export function fetchIntakeRequests(signal?: AbortSignal): Promise<IntakeList> {
  return requestJson<IntakeList>(intakePath(), { signal })
}

export function fetchIntakeRequest(requestId: string, signal?: AbortSignal): Promise<IntakeRequestDetail> {
  return requestJson<IntakeRequestDetail>(intakePath(`/${encodeURIComponent(requestId)}`), { signal })
}

export function intakeFileUrl(file: IntakeFile): string {
  return `${RECONSTRUCTION_URL}${file.url}`
}

export function startIntakeBuild(
  requestId: string,
  overrides: BuildOverrides = {},
): Promise<{ request: IntakeRequestSummary; job: Record<string, unknown> }> {
  return requestJson(intakePath(`/${encodeURIComponent(requestId)}/build`), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(overrides),
  })
}

export function ignoreIntakeRequest(requestId: string): Promise<{ request: IntakeRequestSummary }> {
  return requestJson(intakePath(`/${encodeURIComponent(requestId)}/ignore`), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  })
}

export interface IntakePullResult {
  ok: boolean
  queued: number
  stored: number
  already_present: number
  awaiting_review?: number
  approved?: number
  portal?: string
  unavailable: Array<{ projectId: string; message: string }>
}

/**
 * Asks the engine to fetch the website's waiting queue right now. The engine
 * already does this by itself every few seconds (see fetchIntakeSync), so this
 * is only a "check now" shortcut.
 */
export function pullIntakeRequests(): Promise<IntakePullResult> {
  return requestJson<IntakePullResult>(intakePath('/pull'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  })
}

export interface IntakeSyncStatus {
  auto: boolean
  interval_seconds: number
  last_attempt_at: string | null
  last_success_at: string | null
  last_result: IntakePullResult | null
  last_error: string | null
}

/** When the engine last fetched new submissions and approvals from the website. */
export function fetchIntakeSync(signal?: AbortSignal): Promise<IntakeSyncStatus> {
  return requestJson<IntakeSyncStatus>(`${RECONSTRUCTION_URL}/intake/sync`, { signal })
}

/** The engine's local copy of one website project, if it has one. */
export async function fetchIntakeForProject(
  projectId: string,
  signal?: AbortSignal,
): Promise<IntakeRequestSummary | null> {
  const list = await requestJson<IntakeList>(
    `${intakePath()}?project_id=${encodeURIComponent(projectId)}`,
    { signal },
  )
  return list.requests.find((item) => item.status !== 'ignored') ?? null
}

export function deliverIntakeRequest(
  requestId: string,
): Promise<{ ok: boolean; portal: Record<string, unknown>; request: IntakeRequestSummary }> {
  return requestJson(intakePath(`/${encodeURIComponent(requestId)}/deliver`), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  })
}

export function spanValue(value: number | string | null | undefined): string {
  const parsed = Number(value)
  return Number.isFinite(parsed) && parsed > 0 ? String(parsed) : ''
}
