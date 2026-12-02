'use client'

import { useEffect, useMemo, useRef, useState } from 'react'
import {
  assetUrl,
  fetchScaleReview,
  submitScale,
  type ReconstructionJob,
  type ScalePayload,
  type ScaleReview,
} from '@/lib/reconstruction'

interface ScaleCalibrationReviewProps {
  jobId: string
  onConfirmed: (job: ReconstructionJob) => void
}

type Mode = 'overall_dimensions' | 'two_point'

const UNIT_TO_METRES: Record<string, number> = {
  m: 1,
  cm: 0.01,
  mm: 0.001,
  km: 1000,
  in: 0.0254,
  ft: 0.3048,
  yd: 0.9144,
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function toMetres(value: number, unit: string): number {
  return value * (UNIT_TO_METRES[unit] ?? 1)
}

function formatLength(metres: number | null | undefined): string {
  if (metres == null || !Number.isFinite(metres)) return '—'
  return `${metres.toFixed(2)} m`
}

export default function ScaleCalibrationReview({
  jobId,
  onConfirmed,
}: ScaleCalibrationReviewProps) {
  const [review, setReview] = useState<ScaleReview | null>(null)
  const [mode, setMode] = useState<Mode>('overall_dimensions')
  const [unit, setUnit] = useState('m')
  const [widthInput, setWidthInput] = useState('')
  const [lengthInput, setLengthInput] = useState('')
  const [distanceInput, setDistanceInput] = useState('')
  const [points, setPoints] = useState<[number, number][]>([])
  const [canvasSrc, setCanvasSrc] = useState<string | null>(null)
  const [naturalSize, setNaturalSize] = useState<{ width: number; height: number } | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const imageRef = useRef<HTMLImageElement | null>(null)

  const applyReview = (data: ScaleReview) => {
    setReview(data)
    setCanvasSrc(data.canvas_url ? assetUrl(data.canvas_url) : null)
    if (data.confirmation) {
      setMode(data.confirmation.mode === 'two_point' ? 'two_point' : 'overall_dimensions')
      setUnit(data.confirmation.unit || 'm')
    }
  }

  const refresh = () =>
    fetchScaleReview(jobId)
      .then(applyReview)
      .catch((err) => setError(messageOf(err)))
      .finally(() => setLoading(false))

  useEffect(() => {
    const controller = new AbortController()
    fetchScaleReview(jobId, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return
        applyReview(data)
      })
      .catch((err) => {
        if (controller.signal.aborted) return
        setError(messageOf(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
      return () => controller.abort()
  }, [jobId])

  const footprint = review?.footprint_px ?? review?.proposed?.footprint_px ?? null
  const imageWidth = review?.image_dimensions?.[0] ?? naturalSize?.width ?? 0
  const imageHeight = review?.image_dimensions?.[1] ?? naturalSize?.height ?? 0

  const spanPx = useMemo(() => {
    if (points.length < 2) return null
    const [a, b] = points
    return Math.hypot(b[0] - a[0], b[1] - a[1])
  }, [points])

  // What the client's statement implies, shown before anything is submitted.
  const derived = useMemo(() => {
    if (!footprint || !footprint.width || !footprint.height) return null
    if (mode === 'two_point') {
      const distance = Number(distanceInput)
      if (!spanPx || !Number.isFinite(distance) || distance <= 0) return null
      const scale = spanPx / toMetres(distance, unit)
      if (!Number.isFinite(scale) || scale <= 0) return null
      return {
        scale,
        width_m: footprint.width / scale,
        height_m: footprint.height / scale,
      }
    }
    const width = Number(widthInput)
    const length = Number(lengthInput)
    const hasWidth = Number.isFinite(width) && width > 0
    const hasLength = Number.isFinite(length) && length > 0
    if (!hasWidth && !hasLength) return null
    const scale = hasWidth
      ? footprint.width / toMetres(width, unit)
      : footprint.height / toMetres(length, unit)
    if (!Number.isFinite(scale) || scale <= 0) return null
    return {
      scale,
      width_m: footprint.width / scale,
      height_m: footprint.height / scale,
    }
  }, [mode, footprint, spanPx, distanceInput, widthInput, lengthInput, unit])

  const implausible =
    derived != null &&
    (derived.width_m < 2.5 ||
      derived.width_m > 80 ||
      derived.height_m < 2.5 ||
      derived.height_m > 80)

  const payload = (): ScalePayload | null => {
    if (mode === 'two_point') {
      if (points.length < 2 || !Number.isFinite(Number(distanceInput)) || Number(distanceInput) <= 0) {
        setError('Pick two points on the drawing and enter their real distance.')
        return null
      }
      return {
        mode: 'two_point',
        point_a: points[0],
        point_b: points[1],
        distance: Number(distanceInput),
        unit,
        confirm: false,
      }
    }
    if (!Number(widthInput) && !Number(lengthInput)) {
      setError('Enter the overall width, the overall length, or both.')
      return null
    }
    return {
      mode: 'overall_dimensions',
      width: Number(widthInput) || undefined,
      length: Number(lengthInput) || undefined,
      unit,
      confirm: false,
    }
  }

  const send = async (confirm: boolean) => {
    const base = payload()
    if (!base) return
    setError(null)
    setNotice(null)
    setBusy(true)
    try {
      const { job } = await submitScale(jobId, { ...base, confirm })
      if (confirm) {
        onConfirmed(job)
        setLoading(true)
        await refresh()
      } else {
        setNotice(
          `Proposed calibration: ${Number(
            job.scale_review?.proposed_scale_pixels_per_meter ??
              job.known_dimensions?.width_meters ??
              0,
          ).toFixed(2)} px/m. Nothing has been built yet.`,
        )
      }
    } catch (err) {
      setError(messageOf(err))
    } finally {
      setBusy(false)
    }
  }

  const pickPoint = (event: React.MouseEvent<HTMLDivElement>) => {
    if (review?.status === 'confirmed') return
    const element = imageRef.current
    if (!element || !imageWidth || !imageHeight) return
    const rect = element.getBoundingClientRect()
    if (rect.width <= 0 || rect.height <= 0) return
    const x = ((event.clientX - rect.left) / rect.width) * imageWidth
    const y = ((event.clientY - rect.top) / rect.height) * imageHeight
    setPoints((previous) => (previous.length >= 2 ? [[x, y]] : [...previous, [x, y]]))
    setError(null)
  }

  if (loading) {
    return (
      <section
        className="rounded-[14px] border border-line bg-surface p-6"
        data-testid="scale-review-loading"
      >
        <p className="text-sm text-stone">Loading the drawing&rsquo;s scale state&hellip;</p>
      </section>
    )
  }

  if (!review) {
    return (
      <section className="rounded-[14px] border border-danger/30 bg-danger/[0.06] p-6 text-sm text-danger">
        {error ?? 'The scale review could not be loaded for this job.'}
      </section>
    )
  }

  const confirmed = review.status === 'confirmed'
  const notRequired = review.status === 'not_required'

  return (
    <section
      className="rounded-[14px] border border-line bg-surface p-6"
      data-testid="scale-review"
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h2 className="text-lg text-ink">Confirm the building dimensions</h2>
          <p className="mt-1 max-w-2xl text-xs leading-5 text-stone">
            No dimension could be measured from this drawing. Until you state a real
            size, the model is not built &mdash; so nothing you see later is based on an
            assumed building width.
          </p>
        </div>
        <div className="text-right text-xs text-stone">
          <p>
            Scale:{' '}
            <span className={confirmed || review.scale_resolved ? 'text-forest' : 'text-warning'}>
              {confirmed || review.scale_resolved ? 'confirmed' : 'unconfirmed'}
            </span>
          </p>
          {review.footprint_px ? (
            <p className="mt-0.5 text-stone-light">
              Drawing envelope {Math.round(review.footprint_px.width)} &times;{' '}
              {Math.round(review.footprint_px.height)} px
            </p>
          ) : null}
        </div>
      </div>

      {notRequired && !confirmed ? (
        <p className="mt-4 rounded-[10px] border border-forest/25 bg-forest/[0.06] p-3 text-xs leading-5 text-ink-soft">
          This drawing already carries usable dimension evidence, so no confirmation is
          required. You may still override it below.
        </p>
      ) : null}

      {review.proposed && !confirmed ? (
        <p className="mt-4 rounded-[10px] border border-warning/30 bg-warning/[0.07] p-3 text-xs leading-5 text-ink-soft">
          Without confirmation the engine would have assumed{' '}
          <span className="text-ink">{review.proposed.method}</span>
          {review.proposed.assumed_constant_m ? (
            <>
              {' '}
              from a fixed <span className="text-ink">{review.proposed.assumed_constant_m} m</span>{' '}
              constant
            </>
          ) : null}
          {review.proposed.assumed_footprint_m ? (
            <>
              {' '}
              giving{' '}
              <span className="text-ink">
                {Number(review.proposed.assumed_footprint_m.width).toFixed(1)} &times;{' '}
                {Number(review.proposed.assumed_footprint_m.height).toFixed(1)} m
              </span>
            </>
          ) : null}
          . That guess is not used.
        </p>
      ) : null}

      {confirmed && review.confirmation ? (
        <div className="mt-4 rounded-[10px] border border-forest/25 bg-forest/[0.06] p-3 text-xs leading-5 text-ink-soft">
          <p className="text-ink">Calibration confirmed</p>
          <p className="mt-1">
            {review.confirmation.scale_pixels_per_meter.toFixed(2)} px/m from{' '}
            <span className="capitalize">{review.confirmation.source.replace(/_/g, ' ')}</span>
            {review.confirmation.confidence != null
              ? ` (confidence ${Number(review.confirmation.confidence).toFixed(2)})`
              : ''}
            .
          </p>
          <p className="mt-0.5 text-stone-light">
            Envelope {formatLength(review.confirmation.resulting_footprint_m?.width)} &times;{' '}
            {formatLength(review.confirmation.resulting_footprint_m?.length)} &middot; drawing
            revision {String(review.confirmation.drawing_revision ?? '').slice(0, 12)}
            {review.history?.length ? ` · ${review.history.length} superseded` : ''}
          </p>
        </div>
      ) : null}

      <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)]">
        <div className="lg:sticky lg:top-24 lg:self-start">
          <figure className="overflow-hidden rounded-[12px] border border-line bg-parchment/40">
            <div
              className="relative w-full"
              style={
                imageWidth && imageHeight
                  ? { aspectRatio: `${imageWidth} / ${imageHeight}` }
                  : undefined
              }
              onClick={mode === 'two_point' ? pickPoint : undefined}
              data-testid="scale-canvas-wrap"
            >
              {canvasSrc ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img
                  ref={imageRef}
                  src={canvasSrc}
                  alt="Straightened floor plan used for scale calibration"
                  draggable={false}
                  className={
                    mode === 'two_point' && !confirmed
                      ? 'block h-full w-full cursor-crosshair select-none object-contain'
                      : 'block h-full w-full select-none object-contain'
                  }
                  onLoad={(event) => {
                    const { naturalWidth, naturalHeight } = event.currentTarget
                    if (naturalWidth > 0 && naturalHeight > 0) {
                      setNaturalSize({ width: naturalWidth, height: naturalHeight })
                    }
                  }}
                />
              ) : (
                <div className="flex min-h-64 items-center justify-center p-6 text-sm text-stone">
                  The drawing preview is not available for this job.
                </div>
              )}
              {imageWidth && imageHeight && (points.length > 0 || footprint) ? (
                <svg
                  viewBox={`0 0 ${imageWidth} ${imageHeight}`}
                  className="pointer-events-none absolute inset-0 h-full w-full"
                  aria-label="Scale calibration overlay"
                  data-testid="scale-overlay"
                >
                  {footprint ? (
                    <rect
                      x={footprint.x}
                      y={footprint.y}
                      width={footprint.width}
                      height={footprint.height}
                      fill="none"
                      stroke="#5b7287"
                      strokeOpacity={0.7}
                      strokeWidth={Math.max(1.5, imageWidth / 500)}
                      strokeDasharray={`${imageWidth / 90} ${imageWidth / 140}`}
                    />
                  ) : null}
                  {points.map((point, index) => (
                    <circle
                      key={`pick-${index}`}
                      cx={point[0]}
                      cy={point[1]}
                      r={Math.max(4, imageWidth / 140)}
                      fill="#b07a3f"
                      stroke="#fbf7ef"
                      strokeWidth={Math.max(1, imageWidth / 400)}
                    />
                  ))}
                  {points.length === 2 ? (
                    <line
                      x1={points[0][0]}
                      y1={points[0][1]}
                      x2={points[1][0]}
                      y2={points[1][1]}
                      stroke="#b07a3f"
                      strokeWidth={Math.max(1.5, imageWidth / 300)}
                    />
                  ) : null}
                </svg>
              ) : null}
            </div>
          </figure>
          <p className="mt-2 text-[11px] leading-5 text-stone-light">
            {mode === 'two_point' && !confirmed
              ? points.length === 0
                ? 'Click the start of a known distance on the drawing.'
                : points.length === 1
                  ? 'Now click the other end of that distance.'
                  : `Measured ${spanPx ? Math.round(spanPx) : 0} px. Click again to restart.`
              : 'The dashed rectangle is the detected building envelope.'}
          </p>
        </div>

        <div>
          <div className="flex gap-1 rounded-[10px] border border-line bg-parchment/40 p-1">
            {(
              [
                ['overall_dimensions', 'Overall width / length'],
                ['two_point', 'Measure two points'],
              ] as [Mode, string][]
            ).map(([value, label]) => (
              <button
                key={value}
                type="button"
                onClick={() => {
                  setMode(value)
                  setError(null)
                }}
                className={
                  mode === value
                    ? 'flex-1 rounded-[7px] bg-surface px-3 py-1.5 text-xs text-ink shadow-sm'
                    : 'flex-1 rounded-[7px] px-3 py-1.5 text-xs text-stone hover:text-ink'
                }
                aria-pressed={mode === value}
                data-testid={`scale-mode-${value}`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="mt-4 space-y-3">
            {mode === 'overall_dimensions' ? (
              <>
                <label className="block text-xs text-stone">
                  Overall width (optional)
                  <input
                    type="number"
                    min={0}
                    step="0.01"
                    value={widthInput}
                    onChange={(event) => setWidthInput(event.target.value)}
                    placeholder="e.g. 12"
                    className="mt-1 w-full rounded-[7px] border border-line-strong bg-surface px-2.5 py-1.5 text-sm text-ink focus:border-forest-soft focus:outline-none focus:ring-2 focus:ring-forest/15"
                    data-testid="scale-width"
                  />
                </label>
                <label className="block text-xs text-stone">
                  Overall length (optional)
                  <input
                    type="number"
                    min={0}
                    step="0.01"
                    value={lengthInput}
                    onChange={(event) => setLengthInput(event.target.value)}
                    placeholder="e.g. 9"
                    className="mt-1 w-full rounded-[7px] border border-line-strong bg-surface px-2.5 py-1.5 text-sm text-ink focus:border-forest-soft focus:outline-none focus:ring-2 focus:ring-forest/15"
                    data-testid="scale-length"
                  />
                </label>
              </>
            ) : (
              <label className="block text-xs text-stone">
                Real distance between the two points
                <input
                  type="number"
                  min={0}
                  step="0.01"
                  value={distanceInput}
                  onChange={(event) => setDistanceInput(event.target.value)}
                  placeholder="e.g. 4.2"
                  className="mt-1 w-full rounded-[7px] border border-line-strong bg-surface px-2.5 py-1.5 text-sm text-ink focus:border-forest-soft focus:outline-none focus:ring-2 focus:ring-forest/15"
                  data-testid="scale-distance"
                />
              </label>
            )}

            <label className="block text-xs text-stone">
              Units
              <select
                value={unit}
                onChange={(event) => setUnit(event.target.value)}
                className="mt-1 w-full rounded-[7px] border border-line-strong bg-surface px-2.5 py-1.5 text-sm text-ink focus:border-forest-soft focus:outline-none focus:ring-2 focus:ring-forest/15"
                data-testid="scale-unit"
              >
                {(review.units ?? Object.keys(UNIT_TO_METRES)).map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </label>

            <div className="rounded-[10px] border border-line bg-parchment/40 p-3 text-xs leading-5 text-stone">
              <p className="text-ink">Resulting building</p>
              {derived ? (
                <>
                  <p className="mt-1">
                    {derived.width_m.toFixed(2)} &times; {derived.height_m.toFixed(2)} m at{' '}
                    {derived.scale.toFixed(2)} px/m
                  </p>
                  {implausible ? (
                    <p className="mt-1 text-danger">
                      That is outside the supported 2.5&ndash;80 m envelope. Check the value,
                      the unit, and which points you picked.
                    </p>
                  ) : null}
                </>
              ) : (
                <p className="mt-1 text-stone-light">
                  {mode === 'two_point'
                    ? 'Pick two points and enter their distance.'
                    : 'Enter a width or a length.'}
                </p>
              )}
            </div>
          </div>
        </div>
      </div>

      {notice && (
        <div className="mt-4 rounded-[10px] border border-forest/25 bg-forest/[0.06] p-3 text-sm text-ink-soft">
          {notice}
        </div>
      )}

      {error && (
        <div className="mt-4 rounded-[10px] border border-danger/30 bg-danger/[0.06] p-3 text-sm text-danger">
          {error}
        </div>
      )}

      <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
        <p className="text-[11px] leading-5 text-stone">
          The calibration is stored with its source, confidence and the exact drawing it was
          measured on, and survives a restart or retry.
        </p>
        <div className="flex gap-2">
          <button
            type="button"
            onClick={() => send(false)}
            disabled={busy || !derived}
            className="btn btn-ghost"
            data-testid="scale-preview"
          >
            Preview
          </button>
          <button
            type="button"
            onClick={() => send(true)}
            disabled={busy || !derived || implausible}
            className="btn btn-primary"
            data-testid="scale-confirm"
          >
            {busy ? 'Working' : 'Confirm and continue'}
          </button>
        </div>
      </div>
    </section>
  )
}
