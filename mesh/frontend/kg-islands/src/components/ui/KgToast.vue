<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from "vue";

const props = withDefaults(
  defineProps<{ message?: string; ms?: number }>(),
  { message: "", ms: 2400 }
);

const visible = ref(false);
let timer = 0;

watch(
  () => props.message,
  (m) => {
    clearTimeout(timer);
    if (!m) {
      visible.value = false;
      return;
    }
    visible.value = true;
    timer = window.setTimeout(() => {
      visible.value = false;
    }, props.ms);
  }
);

onBeforeUnmount(() => clearTimeout(timer));
</script>

<template>
  <Teleport to="body">
    <Transition name="kg-m-fade">
      <div v-if="visible && message" class="kg-itoast" role="status">{{ message }}</div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.kg-itoast {
  position: fixed;
  left: 50%;
  bottom: 1.35rem;
  transform: translateX(-50%);
  z-index: 90;
  padding: 0.5rem 0.85rem;
  border-radius: 999px;
  background: rgba(250, 249, 246, 0.96);
  border: 1px solid var(--kg-line, #e6e3db);
  box-shadow: var(--kg-shadow);
  font-size: 0.8rem;
  font-weight: 600;
  color: var(--kg-ink2);
}
</style>
