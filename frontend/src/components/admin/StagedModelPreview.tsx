'use client'

import { Bounds, OrbitControls, useGLTF } from '@react-three/drei'
import { Canvas } from '@react-three/fiber'
import { Component, Suspense, type ReactNode } from 'react'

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
  return (
    <div className={className}>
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
    </div>
  )
}
