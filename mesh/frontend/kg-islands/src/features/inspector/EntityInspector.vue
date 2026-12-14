<script setup lang="ts">
import { ref, watch } from "vue";
import { KgBadge, KgButton, KgLoadingState } from "@/components/ui";
import type { EntityDetailDTO } from "@/features/graph/types";
import RelatedList from "./RelatedList.vue";

const props = defineProps<{
  id: string;
  data?: EntityDetailDTO;
  loading?: boolean;
  error?: string;
}>();

const emit = defineEmits<{
  expand: [id: string];
  collapse: [id: string];
  openRelation: [id: string];
  refreshed: [data: EntityDetailDTO];
}>();

const KIND_OPTIONS = [
  { id: "company", label: "公司" },
  { id: "person", label: "人物" },
  { id: "team", label: "团队" },
  { id: "product", label: "产品" },
  { id: "project", label: "项目" },
];

const editOpen = ref(false);
const kindVal = ref("");
const aliasesVal = ref("");
const rolesVal = ref("");
const saveMsg = ref("");
const saving = ref(false);

watch(
  () => props.data,
  (d) => {
    kindVal.value = String(d?.kind || d?.db_kind || "company");
    aliasesVal.value = (d?.aliases || []).filter(Boolean).join(", ");
    rolesVal.value = String(d?.roles || "");
  },
  { immediate: true },
);

const canWrite = () => {
  const id = props.data?.db_id;
  return id !== undefined && id !== null && String(id) !== "";
};

async function post(url: string, body: Record<string, unknown>) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok && !!(data as { ok?: boolean }).ok, data: data as Record<string, unknown> };
}

async function saveAll() {
  if (!canWrite() || saving.value) return;
  saving.value = true;
  saveMsg.value = "";
  const dbId = Number(props.data!.db_id);
  try {
    const k = await post("/admin/kg/api/entity/kind", { db_id: dbId, kind: kindVal.value });
    if (!k.ok) {
      saveMsg.value = `类型失败：${k.data.error || ""}`;
      return;
    }
    const a = await post("/admin/kg/api/entity/aliases", { db_id: dbId, aliases: aliasesVal.value });
    if (!a.ok) {
      saveMsg.value = `别名失败：${a.data.error || ""}`;
      return;
    }
    const r = await post("/admin/kg/api/entity/roles", { db_id: dbId, roles: rolesVal.value });
    if (!r.ok) {
      saveMsg.value = `备注失败：${r.data.error || ""}`;
      return;
    }
    saveMsg.value = "已保存";
    const next: EntityDetailDTO = {
      id: props.data?.id || props.id,
      name: props.data?.name || props.id,
      ...(props.data || {}),
      kind: kindVal.value,
      kind_label: KIND_OPTIONS.find((x) => x.id === kindVal.value)?.label || kindVal.value,
      aliases: aliasesVal.value
        .split(/[,，、;/|]/)
        .map((s) => s.trim())
        .filter(Boolean),
      roles: rolesVal.value,
    };
    emit("refreshed", next);
  } catch (e) {
    saveMsg.value = e instanceof Error ? e.message : String(e);
  } finally {
    saving.value = false;
  }
}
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
          <span v-if="data?.db_id" class="kg-source-tag">db #{{ data.db_id }}</span>
          <KgBadge v-else tone="warn">无库行</KgBadge>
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
        <a
          class="kg-btn-link"
          :href="
            data?.db_id
              ? `/admin/kg/entities/by-id/${data.db_id}`
              : `/admin/kg/entities/${encodeURIComponent(id)}`
          "
        >完整详情</a>
        <a
          class="kg-btn-link"
          :href="
            data?.db_id
              ? `/admin/kg/graph?focus_db_id=${data.db_id}`
              : `/admin/kg/graph?focus=${encodeURIComponent(id)}`
          "
        >设为中心</a>
        <KgButton
          v-if="canWrite()"
          size="sm"
          :disabled="saving"
          @click="editOpen = !editOpen"
        >
          {{ editOpen ? "收起编辑" : "编辑属性" }}
        </KgButton>
        <KgButton v-else size="sm" disabled title="派生节点无 db_id，无法写回">编辑属性</KgButton>
      </div>

      <div v-if="editOpen && canWrite()" class="edit-panel">
        <label>
          类型
          <select v-model="kindVal">
            <option v-for="t in KIND_OPTIONS" :key="t.id" :value="t.id">{{ t.label }}</option>
          </select>
        </label>
        <label>
          别名（逗号分隔）
          <input v-model="aliasesVal" type="text" />
        </label>
        <label>
          角色备注
          <input v-model="rolesVal" type="text" />
        </label>
        <KgButton variant="primary" size="sm" :disabled="saving" @click="saveAll">保存</KgButton>
        <p v-if="saveMsg" class="edit-hint">{{ saveMsg }}</p>
      </div>
      <p v-else-if="!canWrite()" class="edit-hint">派生端点无库行 — 不会伪造保存成功</p>
    </template>
  </div>
</template>

<style scoped>
.edit-panel {
  margin-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.edit-panel label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  opacity: 0.8;
}
.edit-panel input,
.edit-panel select {
  font: inherit;
  padding: 6px 8px;
  border: 1px solid var(--kg-line, #d7ddd8);
  border-radius: 6px;
  background: var(--kg-surface, #fff);
}
</style>
