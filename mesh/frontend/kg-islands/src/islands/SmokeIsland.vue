<script setup lang="ts">
import { ref } from "vue";
import { KgBadge, KgButton, KgDrawer, KgLoadingState, KgToast } from "@/components/ui";
import { prefersReducedMotion } from "@/motion";

const drawerOpen = ref(false);
const toast = ref("");
const loading = ref(false);
const ticks = ref(0);

function ping() {
  ticks.value += 1;
  toast.value = `Island OK · ${ticks.value} · reduced-motion=${prefersReducedMotion() ? "on" : "off"}`;
}

async function pretendLoad() {
  loading.value = true;
  await new Promise((r) => setTimeout(r, prefersReducedMotion() ? 80 : 600));
  loading.value = false;
  toast.value = "LoadingState 完成";
}
</script>

<template>
  <div class="smoke">
    <header class="smoke-h">
      <div>
        <div class="kicker">Vue Island · smoke</div>
        <h2>SSR + Vue 3 挂载测试</h2>
        <p>鉴权仍由 Jinja/Session；本岛只占 <code>#kg-island-smoke</code>。</p>
      </div>
      <KgBadge tone="ok">mounted</KgBadge>
    </header>

    <div class="row">
      <KgButton variant="primary" @click="ping">触发 Toast</KgButton>
      <KgButton @click="drawerOpen = true">打开 Drawer</KgButton>
      <KgButton variant="ghost" @click="pretendLoad">Loading</KgButton>
    </div>

    <div v-if="loading" class="pad">
      <KgLoadingState label="模拟异步…" />
    </div>

    <KgDrawer v-model:open="drawerOpen" title="检查器骨架">
      <p class="muted">这是基础 Drawer 组件。后续 Graph Inspector / Entity Inspector 复用同一套。</p>
      <p class="muted">Token 来自 <code>--kg-*</code>，无 Element Plus。</p>
    </KgDrawer>

    <KgToast :message="toast" />
  </div>
</template>

<style scoped>
.smoke {
  border: 1px solid var(--kg-line, #e6e3db);
  border-radius: 14px;
  background: var(--kg-surface, #fff);
  box-shadow: var(--kg-shadow);
  padding: 1.25rem 1.35rem 1.4rem;
}
.smoke-h {
  display: flex;
  justify-content: space-between;
  gap: 1rem;
  align-items: flex-start;
  margin-bottom: 1rem;
}
.kicker {
  font-size: 0.68rem;
  font-weight: 650;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--kg-muted);
}
h2 {
  margin: 0.2rem 0 0.35rem;
  font-family: var(--kg-display, Georgia, serif);
  font-size: 1.35rem;
  font-weight: 550;
  letter-spacing: -0.03em;
}
p {
  margin: 0;
  color: var(--kg-muted);
  font-size: 0.88rem;
}
.row {
  display: flex;
  flex-wrap: wrap;
  gap: 0.45rem;
}
.pad {
  margin-top: 0.85rem;
}
.muted {
  color: var(--kg-ink2);
  font-size: 0.88rem;
  line-height: 1.55;
  margin: 0 0 0.75rem;
}
code {
  font-family: var(--kg-mono, ui-monospace, monospace);
  font-size: 0.8em;
}
</style>
