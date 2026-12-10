<script setup lang="ts">
withDefaults(
  defineProps<{
    variant?: "default" | "primary" | "ghost";
    size?: "sm" | "md";
    disabled?: boolean;
    type?: "button" | "submit" | "reset";
  }>(),
  { variant: "default", size: "md", disabled: false, type: "button" }
);
</script>

<template>
  <button
    class="kg-ibtn"
    :class="[`is-${variant}`, `is-${size}`]"
    :disabled="disabled"
    :type="type"
  >
    <slot />
  </button>
</template>

<style scoped>
.kg-ibtn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.35rem;
  border-radius: var(--kg-r-sm, 8px);
  border: 1px solid var(--kg-line, #e6e3db);
  background: var(--kg-surface, #fff);
  color: var(--kg-ink, #1c2420);
  font: inherit;
  font-weight: 600;
  cursor: pointer;
  transition:
    background var(--kg-motion-micro, 120ms) var(--kg-ease),
    border-color var(--kg-motion-micro, 120ms) var(--kg-ease),
    transform var(--kg-motion-micro, 120ms) var(--kg-ease),
    box-shadow var(--kg-motion-micro, 120ms) var(--kg-ease);
}
.kg-ibtn.is-md {
  height: 2.15rem;
  padding: 0 0.9rem;
  font-size: 0.84rem;
}
.kg-ibtn.is-sm {
  height: 1.85rem;
  padding: 0 0.7rem;
  font-size: 0.78rem;
}
.kg-ibtn:hover:not(:disabled) {
  border-color: var(--kg-line2, #d8d4cb);
  box-shadow: var(--kg-shadow);
}
.kg-ibtn:active:not(:disabled) {
  transform: scale(0.98);
}
.kg-ibtn.is-primary {
  background: var(--kg-brand, #174b3d);
  border-color: var(--kg-brand, #174b3d);
  color: #fff;
}
.kg-ibtn.is-primary:hover:not(:disabled) {
  background: #1d5747;
  border-color: #1d5747;
}
.kg-ibtn.is-ghost {
  background: transparent;
}
.kg-ibtn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
</style>
