<script setup lang="ts">
import { watch } from "vue";

const open = defineModel<boolean>("open", { default: false });

defineProps<{ title?: string }>();

watch(open, (v) => {
  document.body.style.overflow = v ? "hidden" : "";
});
</script>

<template>
  <Teleport to="body">
    <Transition name="kg-m-fade">
      <div v-if="open" class="kg-idrawer-mask" @click="open = false" />
    </Transition>
    <Transition name="kg-m-drawer">
      <aside v-if="open" class="kg-idrawer" role="dialog" aria-modal="true">
        <header class="kg-idrawer-h">
          <h2>{{ title }}</h2>
          <button type="button" class="kg-idrawer-x" aria-label="关闭" @click="open = false">×</button>
        </header>
        <div class="kg-idrawer-b">
          <slot />
        </div>
      </aside>
    </Transition>
  </Teleport>
</template>

<style scoped>
.kg-idrawer-mask {
  position: fixed;
  inset: 0;
  z-index: 80;
  background: rgba(28, 36, 32, 0.28);
}
.kg-idrawer {
  position: fixed;
  top: 0;
  right: 0;
  z-index: 81;
  width: min(24rem, 92vw);
  height: 100vh;
  background: var(--kg-surface, #fff);
  border-left: 1px solid var(--kg-line, #e6e3db);
  box-shadow: var(--kg-shadow-float);
  display: flex;
  flex-direction: column;
}
.kg-idrawer-h {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 1rem 1.15rem;
  border-bottom: 1px solid var(--kg-line, #e6e3db);
}
.kg-idrawer-h h2 {
  margin: 0;
  font-family: var(--kg-display, Georgia, serif);
  font-size: 1.15rem;
  font-weight: 550;
  letter-spacing: -0.02em;
}
.kg-idrawer-x {
  border: 0;
  background: transparent;
  font-size: 1.35rem;
  line-height: 1;
  color: var(--kg-muted);
  cursor: pointer;
}
.kg-idrawer-b {
  flex: 1;
  overflow: auto;
  padding: 1.1rem 1.15rem;
}
</style>
