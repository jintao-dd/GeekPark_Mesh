<script setup lang="ts">
import type { LayoutName } from "./types";

defineProps<{
  searchQuery: string;
  kindFilter: string;
  relFilter: string;
  layout: LayoutName;
  pathOn: boolean;
  kinds: string[];
  edgeTypes: { id: string; label: string }[];
  busy: boolean;
}>();

const emit = defineEmits<{
  "update:searchQuery": [v: string];
  "update:kindFilter": [v: string];
  "update:relFilter": [v: string];
  search: [];
  layout: [name: LayoutName];
  expand: [];
  collapse: [];
  path: [];
  fit: [];
  clear: [];
  fullscreen: [];
}>();

const layouts: { id: LayoutName; label: string; title: string }[] = [
  { id: "cose", label: "力", title: "力导向" },
  { id: "concentric", label: "同", title: "同心" },
  { id: "breadthfirst", label: "层", title: "层次" },
  { id: "circle", label: "环", title: "环形" },
];
</script>

<template>
  <div class="kgx-floatbar" role="toolbar" aria-label="探索工具">
    <div class="kgx-search">
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="11" cy="11" r="6.5" fill="none" stroke="currentColor" stroke-width="1.6" />
        <path d="M16.2 16.2 20 20" fill="none" stroke="currentColor" stroke-width="1.6" />
      </svg>
      <input
        type="search"
        placeholder="搜索实体"
        autocomplete="off"
        :value="searchQuery"
        :disabled="busy"
        @input="emit('update:searchQuery', ($event.target as HTMLInputElement).value)"
        @keydown.enter.prevent="emit('search')"
      >
      <button type="button" :disabled="busy" @click="emit('search')">定位</button>
    </div>

    <div class="kgx-sep" aria-hidden="true" />
    <span class="kgx-group-label">筛选</span>
    <select
      aria-label="实体类型"
      title="实体类型"
      :value="kindFilter"
      :disabled="busy"
      @change="emit('update:kindFilter', ($event.target as HTMLSelectElement).value)"
    >
      <option value="">实体</option>
      <option v-for="k in kinds" :key="k" :value="k">{{ k }}</option>
    </select>
    <select
      aria-label="关系类型"
      title="关系类型"
      :value="relFilter"
      :disabled="busy"
      @change="emit('update:relFilter', ($event.target as HTMLSelectElement).value)"
    >
      <option value="">关系</option>
      <option v-for="t in edgeTypes" :key="t.id" :value="t.id">{{ t.label }}</option>
    </select>

    <div class="kgx-sep" aria-hidden="true" />
    <span class="kgx-group-label">布局</span>
    <div class="kgx-seg" data-kg-layouts>
      <button
        v-for="l in layouts"
        :key="l.id"
        type="button"
        :class="{ 'is-on': layout === l.id }"
        :title="l.title"
        :disabled="busy"
        @click="emit('layout', l.id)"
      >{{ l.label }}</button>
    </div>

    <div class="kgx-sep" aria-hidden="true" />
    <span class="kgx-group-label">探索</span>
    <button type="button" class="kgx-tool" title="展开关联" :disabled="busy" @click="emit('expand')">展开</button>
    <button type="button" class="kgx-tool" title="折叠展开" :disabled="busy" @click="emit('collapse')">折叠</button>
    <button
      type="button"
      class="kgx-tool"
      :class="{ 'is-on': pathOn }"
      title="路径探索"
      :disabled="busy"
      @click="emit('path')"
    >路径</button>
    <button type="button" class="kgx-tool" title="适配画布" :disabled="busy" @click="emit('fit')">适配</button>
    <button type="button" class="kgx-tool" title="重置焦点" :disabled="busy" @click="emit('clear')">重置</button>
    <button type="button" class="kgx-tool" title="全屏" @click="emit('fullscreen')">全屏</button>
  </div>
</template>
