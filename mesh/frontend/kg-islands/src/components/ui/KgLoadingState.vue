<script setup lang="ts">
defineProps<{ label?: string }>();
</script>

<template>
  <div class="kg-iload" role="status" aria-live="polite">
    <span class="spin" aria-hidden="true" />
    <span>{{ label || "加载中…" }}</span>
  </div>
</template>

<style scoped>
.kg-iload {
  display: inline-flex;
  align-items: center;
  gap: 0.55rem;
  color: var(--kg-muted);
  font-size: 0.86rem;
}
.spin {
  width: 1rem;
  height: 1rem;
  border-radius: 50%;
  border: 2px solid rgba(23, 75, 61, 0.15);
  border-top-color: var(--kg-brand, #174b3d);
  animation: kgSpin 0.7s linear infinite;
}
@media (prefers-reduced-motion: reduce) {
  .spin {
    animation: none;
    border-top-color: rgba(23, 75, 61, 0.45);
  }
}
@keyframes kgSpin {
  to {
    transform: rotate(360deg);
  }
}
</style>
