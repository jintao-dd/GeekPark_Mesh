<script setup lang="ts">
import type { RelationDetailDTO } from "@/features/graph/types";

const props = defineProps<{
  entityId: string;
  relations?: RelationDetailDTO[];
}>();

const emit = defineEmits<{
  openRelation: [id: string];
}>();

function otherName(r: RelationDetailDTO) {
  return r.source_entity === props.entityId ? r.target_name : r.source_name;
}
</script>

<template>
  <div>
    <div class="k">关联关系</div>
    <ul v-if="relations?.length" class="kg-rel-mini">
      <li v-for="r in relations.slice(0, 6)" :key="r.id">
        <button type="button" @click="emit('openRelation', r.id)">
          {{ r.type_label || r.type || "关系" }}
        </button>
        <span>{{ otherName(r) || "" }}</span>
      </li>
    </ul>
    <p v-else class="kg-muted kg-sm">当前视图未见更多关联；可尝试「展开关联」。</p>
  </div>
</template>

<style scoped>
.k {
  margin-top: 0.85rem;
  font-size: 0.72rem;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  opacity: 0.55;
}
.kg-rel-mini {
  list-style: none;
  margin: 0.4rem 0 0;
  padding: 0;
}
.kg-rel-mini li {
  display: flex;
  justify-content: space-between;
  gap: 0.5rem;
  padding: 0.35rem 0;
  border-bottom: 1px solid rgba(255, 255, 255, 0.06);
  font-size: 0.85rem;
}
.kg-rel-mini button {
  background: none;
  border: 0;
  color: inherit;
  cursor: pointer;
  text-align: left;
  padding: 0;
  text-decoration: underline;
  text-underline-offset: 2px;
}
.kg-muted {
  opacity: 0.55;
}
.kg-sm {
  font-size: 0.8rem;
}
</style>
