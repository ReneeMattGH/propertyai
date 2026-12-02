'use client'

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

export default function QaWorldViewer({
  glbUrl,
  collisionUrl,
  className,
}: {
  glbUrl: string
  collisionUrl: string | null
  className?: string
}) {
  return <DeliveredWorld glbUrl={glbUrl} collisionUrl={collisionUrl} className={className} />
}
