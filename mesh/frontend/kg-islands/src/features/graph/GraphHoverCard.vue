<script setup lang="ts">
defineProps<{
  visible: boolean;
  x: number;
  y: number;
  title: string;
  meta: string;
}>();
</script>

<template>
  <div
    class="kgx-hovercard"
    :class="{ 'is-on': visible }"
    :hidden="!visible"
    :style="{ left: `${x}px`, top: `${y}px` }"
  >
    <div class="t">{{ title }}</div>
    <div class="m">{{ meta }}</div>
  </div>
</template>
