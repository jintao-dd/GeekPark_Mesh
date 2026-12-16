<script setup lang="ts">
import { computed } from "vue";
import { KgBadge, KgButton, KgLoadingState } from "@/components/ui";
import type { RelationDetailDTO } from "@/features/graph/types";
import EvidenceBlock from "./EvidenceBlock.vue";

const EDIT_DISABLED_REASON = "关系写入走周报草稿审校";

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

const sourceId = computed(() => props.data?.source_entity || "");
const targetId = computed(() => props.data?.target_entity || "");
</script>

<template>
  <div>
    <KgLoadingState v-if="loading && !data" label="加载关系…" />
    <template v-else>
      <div class="kg-detail-head">
        <div class="k" style="margin-top: 0">关系</div>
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
        :issue="data?.issue_slug || data?.issue"
        :issue-label="data?.issue_label"
        :body="data?.body"
        :data-source="String(data?.source || 'derived')"
        :evidence="data?.evidence"
        :item-ids="data?.item_ids"
        :provenance-ok="data?.provenance_ok"
        :weak="!!data?.weak"
      />

      <div class="kg-detail-actions">
        <KgButton variant="primary" size="sm" @click="emit('highlight', id)">高亮路径</KgButton>
        <KgButton
          v-if="sourceId && targetId"
          size="sm"
          @click="emit('pathEnds', sourceId, targetId)"
        >
          路径探索两端
        </KgButton>
        <a
          v-if="data?.weak && (data?.issue_slug || data?.issue)"
          class="kg-btn-link"
          :href="`/admin/issue/${encodeURIComponent(String(data.issue_slug || data.issue))}#weakBox`"
        >草稿审校</a>
        <KgButton size="sm" disabled :title="EDIT_DISABLED_REASON">编辑关系</KgButton>
      </div>
      <p class="edit-hint">关系写入走周报草稿审校 — 不会在 KG 内静默改 published_json</p>
    </template>
  </div>
</template>
