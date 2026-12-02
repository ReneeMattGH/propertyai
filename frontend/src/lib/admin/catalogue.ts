"use client";

import { useEffect, useState } from "react";

/**
 * Finish packages come from the website's catalogue.json, which the engine
 * generates (export_catalogue.py). It is read through this app's
 * /portal-catalogue.json forward so the list is never copied by hand.
 */
export interface FinishPreset {
  id: string;
  label: string;
  style: string;
  style_label: string;
  variant: number;
  description: string;
}

export function useFinishPresets(): FinishPreset[] {
  const [presets, setPresets] = useState<FinishPreset[]>([]);
  useEffect(() => {
    let active = true;
    fetch("/portal-catalogue.json", { cache: "force-cache" })
      .then((response) => (response.ok ? response.json() : null))
      .then((catalogue: { finishes?: FinishPreset[] } | null) => {
        if (active && Array.isArray(catalogue?.finishes)) setPresets(catalogue.finishes);
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, []);
  return presets;
}

export function findPreset(presets: FinishPreset[], id: string | null | undefined): FinishPreset | null {
  if (!id) return null;
  return presets.find((preset) => preset.id === id) ?? null;
}
