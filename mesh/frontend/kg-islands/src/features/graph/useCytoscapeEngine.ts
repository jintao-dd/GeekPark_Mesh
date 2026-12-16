import { onBeforeUnmount, shallowRef, type Ref, type ShallowRef } from "vue";
import {
  createCytoscapeEngine,
  type CytoscapeEngine,
} from "./createCytoscapeEngine";
import type { GraphPayload } from "./types";

export interface UseCytoscapeEngineResult {
  engine: ShallowRef<CytoscapeEngine | null>;
  mount: (container: HTMLElement, payload: GraphPayload) => CytoscapeEngine;
  destroy: () => void;
}

/**
 * Vue lifecycle wrapper around createCytoscapeEngine.
 * Guarantees destroy on unmount (layouts stopped, listeners unbound).
 */
export function useCytoscapeEngine(): UseCytoscapeEngineResult {
  const engine: ShallowRef<CytoscapeEngine | null> = shallowRef(null);

  function destroy() {
    engine.value?.destroy(true);
    engine.value = null;
  }

  function mount(container: HTMLElement, payload: GraphPayload): CytoscapeEngine {
    destroy();
    const eng = createCytoscapeEngine(container);
    eng.init(payload);
    engine.value = eng;
    return eng;
  }

  onBeforeUnmount(destroy);

  return { engine, mount, destroy };
}

export type EngineRef = Ref<CytoscapeEngine | null>;
