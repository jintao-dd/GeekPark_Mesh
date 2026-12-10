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
        <div class="k" style="margin-top: 0">实体</div>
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
        <KgButton variant="primary" size="sm" @click="emit('expand', id)">展开关联</KgButton>
        <KgButton size="sm" @click="emit('collapse', id)">折叠展开</KgButton>
        <a class="kg-btn-link" :href="`/admin/kg/entities/${encodeURIComponent(id)}`">完整详情</a>
        <a class="kg-btn-link" :href="`/admin/kg/graph?focus=${encodeURIComponent(id)}`">设为中心</a>
        <KgButton size="sm" disabled :title="EDIT_DISABLED_REASON">编辑属性</KgButton>
      </div>
      <p class="edit-hint">{{ EDIT_DISABLED_REASON }} — 不会伪造保存成功</p>
    </template>
  </div>
</template>
