<script setup lang="ts">
const open = defineModel<boolean>("open", { default: false });
defineProps<{ title?: string }>();
</script>

<template>
  <Teleport to="body">
    <Transition name="kg-m-fade">
      <div v-if="open" class="kg-imodal-mask" @click.self="open = false">
        <Transition name="kg-m-modal" appear>
          <div v-if="open" class="kg-imodal" role="dialog" aria-modal="true">
            <header>
              <h2>{{ title }}</h2>
              <button type="button" aria-label="关闭" @click="open = false">×</button>
            </header>
            <div class="body"><slot /></div>
          </div>
        </Transition>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.kg-imodal-mask {
  position: fixed;
  inset: 0;
  z-index: 85;
  display: grid;
  place-items: center;
  background: rgba(28, 36, 32, 0.32);
  padding: 1rem;
}
.kg-imodal {
  width: min(28rem, 100%);
  background: var(--kg-surface, #fff);
  border: 1px solid var(--kg-line);
  border-radius: 14px;
  box-shadow: var(--kg-shadow-float);
}
header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 0.9rem 1.1rem;
  border-bottom: 1px solid var(--kg-line);
}
h2 {
  margin: 0;
  font-family: var(--kg-display, Georgia, serif);
  font-size: 1.1rem;
  font-weight: 550;
}
button {
  border: 0;
  background: transparent;
  font-size: 1.25rem;
  cursor: pointer;
  color: var(--kg-muted);
}
.body {
  padding: 1.1rem;
}
</style>
