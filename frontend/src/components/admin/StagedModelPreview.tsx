'use client'

import { Bounds, OrbitControls, useGLTF } from '@react-three/drei'
import { Canvas } from '@react-three/fiber'
import { Component, Suspense, useEffect, useRef, useState, type ReactNode } from 'react'

/**
 * Orbit preview of the model the worker staged for founder QA. It loads the
 * same GLB the client will receive once it is published, from its signed
 * storage link, so what is checked here is exactly what ships.
 */
function Model({ url }: { url: string }) {
  const { scene } = useGLTF(url)
  return <primitive object={scene} />
}

class PreviewBoundary extends Component<{ children: ReactNode }, { failed: string | null }> {
  state = { failed: null as string | null }
  static getDerivedStateFromError(error: unknown) {
    return { failed: error instanceof Error ? error.message : 'The model could not be loaded.' }
  }
  render() {
    if (this.state.failed) {
      return (
        <div className="flex h-full items-center justify-center p-6 text-center text-[12px] text-white/70">
          The staged model could not be shown here ({this.state.failed}). Use the download link to open it.
        </div>
      )
    }
    return this.props.children
  }
}

export default function StagedModelPreview({ glbUrl, className }: { glbUrl: string; className?: string }) {
  const frame = useRef<HTMLDivElement>(null)
  const [fullScreen, setFullScreen] = useState(false)

  useEffect(() => {
    const onChange = () => setFullScreen(document.fullscreenElement === frame.current)
    document.addEventListener('fullscreenchange', onChange)
    return () => document.removeEventListener('fullscreenchange', onChange)
  }, [])

  const toggle = () => {
    if (document.fullscreenElement) void document.exitFullscreen()
    else void frame.current?.requestFullscreen()
  }

  return (
    <div ref={frame} className={`relative bg-[#121614] ${className ?? ''}`}>
      <PreviewBoundary>
        <Canvas camera={{ position: [18, 16, 18], fov: 45 }} dpr={[1, 2]}>
          <color attach="background" args={['#121614']} />
          <hemisphereLight args={['#ffffff', '#4a4a40', 1.1]} />
          <directionalLight position={[20, 30, 10]} intensity={1.4} />
          <Suspense fallback={null}>
            <Bounds fit clip observe margin={1.15}>
              <Model url={glbUrl} />
            </Bounds>
          </Suspense>
          <OrbitControls makeDefault />
        </Canvas>
      </PreviewBoundary>
      <div className="pointer-events-none absolute inset-x-0 top-0 flex items-start justify-between p-3">
        <p className="rounded-md bg-black/50 px-2.5 py-1 text-[11px] text-white/80">
          Drag to turn · right-drag to move · scroll to zoom
        </p>
        <button
          type="button"
          onClick={toggle}
          className="pointer-events-auto rounded-md bg-white/90 px-3 py-1.5 text-[11.5px] font-medium text-[#171713] hover:bg-white"
        >
          {fullScreen ? 'Exit full screen (Esc)' : 'Full screen'}
        </button>
      </div>
    </div>
  )
}
