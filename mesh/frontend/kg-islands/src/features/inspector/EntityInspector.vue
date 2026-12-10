<script setup lang="ts">
import { KgBadge, KgButton, KgLoadingState } from "@/components/ui";
import type { EntityDetailDTO } from "@/features/graph/types";
import { EDIT_DISABLED_REASON } from "./inspectorTypes";
import RelatedList from "./RelatedList.vue";

defineProps<{
  id: string;
  data?: EntityDetailDTO;
  loading?: boolean;
  error?: string;
}>();

const emit = defineEmits<{
  expand: [id: string];
  collapse: [id: string];
  openRelation: [id: string];
}>();
</script>

<template>
  <div>
    <KgLoadingState v-if="loading && !data" label="加载实体…" />
    <template v-else>
      <div class="kg-detail-head">
        <div class="k">实体</div>
        <h3>{{ data?.name || id || "—" }}</h3>
        <div class="kg-detail-tags">
          <KgBadge tone="ok">{{ data?.kind_label || data?.kind || "未分类" }}</KgBadge>
          <span class="kg-source-tag">{{ data?.source || "—" }}</span>
        </div>
        <p class="kg-lead">
          {{
            data?.roles ||
            (data?.source === "derived"
              ? "由周报关系端点派生，库中可能无独立实体行。"
              : "知识资产实体")
          }}
        </p>
      </div>

      <p v-if="error" class="kg-err">详情补全失败：{{ error }}（仍展示画布侧已知字段）</p>

      <div class="kg-kv">
        <div>
          <span>关联度</span>
          <b>{{ data?.degree ?? data?.relation_count ?? "—" }}</b>
        </div>
        <div>
          <span>首次出现</span>
          <b class="kg-mono">{{ data?.first_issue || "—" }}</b>
        </div>
      </div>

      <div class="k">别名</div>
      <p>{{ (data?.aliases || []).filter(Boolean).join("、") || "—" }}</p>

      <RelatedList
        :entity-id="id"
        :relations="data?.relations"
        @open-relation="emit('openRelation', $event)"
      />

      <div class="kg-detail-actions">
        <KgButton variant="primary" @click="emit('expand', id)">展开关联</KgButton>
        <KgButton @click="emit('collapse', id)">折叠展开</KgButton>
        <a class="kg-btn-link" :href="`/admin/kg/entities/${encodeURIComponent(id)}`">完整详情</a>
        <a class="kg-btn-link" :href="`/admin/kg/graph?focus=${encodeURIComponent(id)}`">设为中心</a>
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
  font-size: 1.2rem;
}
.kg-detail-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
  align-items: center;
  margin: 0.4rem 0;
}
.kg-source-tag {
  font-size: 0.75rem;
  opacity: 0.65;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.kg-lead {
  opacity: 0.72;
  font-size: 0.85rem;
  line-height: 1.45;
}
.kg-kv {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0.6rem;
  margin: 0.75rem 0;
}
.kg-kv span {
  display: block;
  font-size: 0.72rem;
  opacity: 0.55;
}
.kg-kv b {
  font-size: 0.95rem;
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
.kg-btn-link {
  display: inline-flex;
  align-items: center;
  padding: 0.35rem 0.7rem;
  border: 1px solid rgba(255, 255, 255, 0.14);
  border-radius: 6px;
  color: inherit;
  text-decoration: none;
  font-size: 0.82rem;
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
