<script setup lang="ts">
defineProps<{ title?: string; hint?: string }>();
</script>

<template>
  <div class="kg-iempty">
    <p class="t">{{ title || "暂无内容" }}</p>
    <p v-if="hint" class="h">{{ hint }}</p>
    <slot />
  </div>
</template>

<style scoped>
.kg-iempty {
  padding: 2rem 1rem;
  text-align: center;
}
.t {
  margin: 0;
  font-size: 0.95rem;
  font-weight: 650;
  color: var(--kg-ink2);
}
.h {
  margin: 0.4rem 0 0;
  font-size: 0.82rem;
  color: var(--kg-muted);
}
</style>
