import { createApp, type Component } from "vue";

const mounted = new WeakMap<Element, ReturnType<typeof createApp>>();

/**
 * Mount exactly one Vue app on a DOM root.
 * Refuses to remount if already owned (island boundary).
 */
export function mountIsland(
  el: Element,
  root: Component,
  props?: Record<string, unknown>
): void {
  if (mounted.has(el)) {
    console.warn("[Mesh KG Islands] root already mounted; skip", el);
    return;
  }
  const app = createApp(root, props);
  app.mount(el);
  mounted.set(el, app);
}

export function unmountIsland(el: Element): void {
  const app = mounted.get(el);
  if (!app) return;
  app.unmount();
  mounted.delete(el);
}
