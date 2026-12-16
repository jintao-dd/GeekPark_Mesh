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
        <span class="kg-muted">{{ otherName(r) || "" }}</span>
      </li>
    </ul>
    <p v-else class="kg-muted kg-sm">当前视图未见更多关联；可尝试「展开关联」。</p>
  </div>
</template>
