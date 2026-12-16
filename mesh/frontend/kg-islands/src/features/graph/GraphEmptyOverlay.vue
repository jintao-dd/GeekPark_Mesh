<script setup lang="ts">
defineProps<{
  state: "idle" | "loading" | "error" | "empty";
  message: string;
}>();
</script>

<template>
  <div
    v-if="state === 'loading' || state === 'error' || state === 'empty'"
    class="kg-graph-overlay"
    :class="`is-${state}`"
  >
    <span v-if="state === 'loading'" class="kg-spinner" aria-hidden="true" />
    <p>{{ message }}</p>
  </div>
</template>
