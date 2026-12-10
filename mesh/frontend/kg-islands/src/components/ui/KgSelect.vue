<script setup lang="ts">
const model = defineModel<string>({ default: "" });
defineProps<{ disabled?: boolean }>();
</script>

<template>
  <select v-model="model" class="kg-iselect" :disabled="disabled">
    <slot />
  </select>
</template>

<style scoped>
.kg-iselect {
  height: 2.15rem;
  border: 1px solid var(--kg-line, #e6e3db);
  border-radius: var(--kg-r-sm, 8px);
  padding: 0 0.55rem;
  font: inherit;
  font-size: 0.84rem;
  background: var(--kg-surface, #fff);
  color: var(--kg-ink);
}
</style>
