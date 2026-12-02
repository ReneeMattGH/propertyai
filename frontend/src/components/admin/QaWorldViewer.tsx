'use client'

import { useState } from 'react'
import dynamic from 'next/dynamic'

/**
 * The client website's own viewer, loaded in the browser only (it needs
 * WebGL). Founders get the same walkthrough, dollhouse, storey and exterior
 * controls the client will see once the model is published.
 */
const DeliveredWorld = dynamic(() => import('@website/components/portal/DeliveredWorld'), {
  ssr: false,
  loading: () => (
    <div className="flex h-full items-center justify-center text-[12px] text-white/60">Loading the 3D viewer…</div>
  ),
})

/** The storage object a signed URL points at, without its token. */
function objectOf(url: string | null): string | null {
  return url ? url.split('?')[0] : null
}

/**
 * The project page refreshes every few seconds and the API signs fresh URLs
 * each time, so the same GLB arrives under a new address on every refresh.
 * Passing that straight to the viewer tore the scene down and rebuilt it
 * (download, shader compile, a new WebGL context) every 6 seconds: the lag,
 * the reset camera and, after a few rebuilds, a lost context. Keep the first
 * URL until the file itself changes.
 */
function useStableUrl(url: string | null): string | null {
  const [stable, setStable] = useState(url)
  if (objectOf(stable) !== objectOf(url)) {
    setStable(url)
    return url
  }
  return stable
}

export default function QaWorldViewer({
  glbUrl,
  collisionUrl,
  className,
}: {
  glbUrl: string
  collisionUrl: string | null
  className?: string
}) {
  const stableGlb = useStableUrl(glbUrl) ?? glbUrl
  const stableCollision = useStableUrl(collisionUrl)
  return <DeliveredWorld glbUrl={stableGlb} collisionUrl={stableCollision} className={className} />
}
