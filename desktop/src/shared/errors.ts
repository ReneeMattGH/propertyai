/**
 * Structured job error codes. Same list as WorldSmith/src/lib/jobErrors.ts,
 * floor_plan_reconstruction/engine/errors.py and the build_job_error_codes
 * table; test/contracts.test.ts checks this copy against the Python one.
 */
export const JOB_ERROR_CODES = {
  SCALE_UNCONFIRMED: false,
  SOURCE_MISSING: false,
  SOURCE_DOWNLOAD_FAILED: true,
  PARSE_FAILED: false,
  GEOMETRY_INVALID: false,
  CONTRACT_INVALID: false,
  VALIDATION_MISMATCH: false,
  QUALITY_GATE_FAILED: false,
  RENDERER_VERSION_MISMATCH: false,
  RENDERER_FAILED: true,
  UPLOAD_FAILED: true,
  LEASE_LOST: true,
  ATTEMPTS_EXHAUSTED: false,
  INTERNAL: false,
} as const;

export type JobErrorCode = keyof typeof JOB_ERROR_CODES;

export class JobError extends Error {
  constructor(
    public readonly code: JobErrorCode,
    message: string,
    public readonly detail: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "JobError";
  }
}

export function asJobError(err: unknown): JobError {
  if (err instanceof JobError) return err;
  const message = err instanceof Error ? err.message : String(err);
  if (/LEASE_LOST/.test(message)) return new JobError("LEASE_LOST", message);
  return new JobError("INTERNAL", message);
}
