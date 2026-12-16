<script setup lang="ts">
const model = defineModel<string>({ default: "" });
defineProps<{ placeholder?: string; type?: string; disabled?: boolean }>();
</script>

<template>
  <input
    v-model="model"
    class="kg-iinput"
    :type="type || 'text'"
    :placeholder="placeholder"
    :disabled="disabled"
  />
</template>

<style scoped>
.kg-iinput {
  height: 2.15rem;
  width: 100%;
  border: 1px solid var(--kg-line, #e6e3db);
  border-radius: var(--kg-r-sm, 8px);
  padding: 0 0.7rem;
  font: inherit;
  font-size: 0.86rem;
  background: var(--kg-surface, #fff);
  color: var(--kg-ink);
  transition:
    border-color var(--kg-motion-micro, 120ms) var(--kg-ease),
    box-shadow var(--kg-motion-micro, 120ms) var(--kg-ease);
}
.kg-iinput:focus {
  outline: none;
  border-color: rgba(23, 75, 61, 0.4);
  box-shadow: 0 0 0 3px var(--kg-brand-soft, rgba(23, 75, 61, 0.08));
}
.kg-iinput:disabled {
  opacity: 0.5;
}
</style>
