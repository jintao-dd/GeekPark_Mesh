<script setup lang="ts">
withDefaults(
  defineProps<{ tone?: "muted" | "ok" | "warn" | "err" | "info" }>(),
  { tone: "muted" }
);
</script>

<template>
  <span class="kg-ibadge" :class="`is-${tone}`"><slot /></span>
</template>

<style scoped>
.kg-ibadge {
  display: inline-flex;
  align-items: center;
  padding: 0.12rem 0.5rem;
  border-radius: 999px;
  font-size: 0.68rem;
  font-weight: 650;
  letter-spacing: 0.02em;
}
.kg-ibadge.is-muted {
  background: #eef1ef;
  color: var(--kg-muted, #7a847c);
}
.kg-ibadge.is-ok {
  background: var(--kg-ok-bg, #eef3ee);
  color: var(--kg-ok, #3a5f40);
}
.kg-ibadge.is-warn {
  background: var(--kg-warn-bg, #f7f1df);
  color: var(--kg-warn, #8a6a1f);
}
.kg-ibadge.is-err {
  background: var(--kg-err-bg, #f8eceb);
  color: var(--kg-err, #8f3a38);
}
.kg-ibadge.is-info {
  background: var(--kg-info-bg, #e9eef1);
  color: var(--kg-info, #4a6570);
}
</style>
