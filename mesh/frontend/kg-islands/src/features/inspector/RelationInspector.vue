<script setup lang="ts">
import { computed } from "vue";
import { KgBadge, KgButton, KgLoadingState } from "@/components/ui";
import type { RelationDetailDTO } from "@/features/graph/types";
import { EDIT_DISABLED_REASON } from "./inspectorTypes";
import EvidenceBlock from "./EvidenceBlock.vue";

const props = defineProps<{
  id: string;
  data?: RelationDetailDTO;
  loading?: boolean;
  error?: string;
}>();

const emit = defineEmits<{
  openEntity: [id: string];
  highlight: [id: string];
  pathEnds: [a: string, b: string];
}>();

function formatPct(n: unknown) {
  const v = Number(n);
  if (!Number.isFinite(v)) return "—";
  return `${Math.round(v * 100)}%`;
}

const sourceId = computed(
  () => props.data?.source_entity || "",
);
const targetId = computed(
  () => props.data?.target_entity || "",
);
</script>

<template>
  <div>
    <KgLoadingState v-if="loading && !data" label="加载关系…" />
    <template v-else>
      <div class="kg-detail-head">
        <div class="k">关系</div>
        <h3>{{ data?.title || data?.type_label || "关系" }}</h3>
        <div class="kg-detail-tags">
          <KgBadge tone="muted">{{ data?.type_label || data?.type || "—" }}</KgBadge>
          <KgBadge :tone="data?.weak ? 'warn' : 'ok'">
            {{ data?.weak ? "弱关系" : "常规" }}
          </KgBadge>
          <span class="kg-source-tag">{{ data?.source || "derived" }}</span>
        </div>
      </div>

      <p v-if="error" class="kg-err">关系详情不可用：{{ error }}</p>

      <div class="kg-path-card">
        <button type="button" @click="sourceId && emit('openEntity', sourceId)">
          {{ data?.source_name || sourceId || "—" }}
        </button>
        <span class="kg-path-arrow" aria-hidden="true">→</span>
        <button type="button" @click="targetId && emit('openEntity', targetId)">
          {{ data?.target_name || targetId || "—" }}
        </button>
      </div>

      <div class="kg-kv">
        <div><span>置信度</span><b class="kg-mono">{{ formatPct(data?.confidence) }}</b></div>
        <div><span>方向</span><b>有向</b></div>
      </div>

      <EvidenceBlock
        :issue="data?.issue_slug"
        :issue-label="data?.issue_label"
        :body="data?.body"
        :data-source="String(data?.source || 'derived')"
      />

      <div class="kg-detail-actions">
        <KgButton variant="primary" @click="emit('highlight', id)">高亮路径</KgButton>
        <KgButton
          v-if="sourceId && targetId"
          @click="emit('pathEnds', sourceId, targetId)"
        >
          路径探索两端
        </KgButton>
        <KgButton disabled :title="EDIT_DISABLED_REASON">编辑属性</KgButton>
      </div>
      <p class="edit-hint">{{ EDIT_DISABLED_REASON }} — 不会伪造保存成功</p>
    </template>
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
.kg-detail-head h3 {
  margin: 0.2rem 0;
  font-size: 1.15rem;
}
.kg-detail-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
  align-items: center;
}
.kg-source-tag {
  font-size: 0.75rem;
  opacity: 0.65;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.kg-path-card {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  margin: 0.85rem 0;
  flex-wrap: wrap;
}
.kg-path-card button {
  background: rgba(255, 255, 255, 0.05);
  border: 1px solid rgba(255, 255, 255, 0.12);
  border-radius: 6px;
  color: inherit;
  padding: 0.4rem 0.65rem;
  cursor: pointer;
  font-size: 0.85rem;
}
.kg-path-arrow {
  opacity: 0.5;
}
.kg-kv {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0.6rem;
}
.kg-kv span {
  display: block;
  font-size: 0.72rem;
  opacity: 0.55;
}
.kg-mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.kg-detail-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.45rem;
  margin-top: 1rem;
}
.kg-err {
  color: #e8b4a0;
  font-size: 0.82rem;
}
.edit-hint {
  margin-top: 0.45rem;
  font-size: 0.72rem;
  opacity: 0.5;
}
</style>
