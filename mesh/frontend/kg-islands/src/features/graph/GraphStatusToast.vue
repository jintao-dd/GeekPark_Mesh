<script setup lang="ts">
defineProps<{ message: string }>();
</script>

<template>
  <div class="kgx-toast" :class="{ 'is-on': !!message }" :hidden="!message">
    {{ message }}
  </div>
</template>
