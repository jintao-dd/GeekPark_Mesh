<script setup lang="ts">
export interface EvidenceItem {
  item_id?: number | string;
  team?: string;
  snippet?: string;
  quote?: string;
  source_label?: string;
  channel?: string;
}

defineProps<{
  issue?: string;
  issueLabel?: string;
  body?: string;
  dataSource?: string;
  evidence?: EvidenceItem[];
  itemIds?: Array<number | string>;
  provenanceOk?: boolean | null;
  weak?: boolean;
}>();
</script>

<template>
  <div class="evidence">
    <div class="k">来源期次</div>
    <p class="kg-mono">
      <a
        v-if="issue"
        :href="weak ? `/admin/issue/${encodeURIComponent(issue)}#weakBox` : `/admin/issue/${encodeURIComponent(issue)}`"
      >{{ issueLabel || issue }}</a>
      <span v-else>—</span>
      <a
        v-if="issue && weak"
        class="review-link"
        :href="`/admin/issue/${encodeURIComponent(issue)}#weakBox`"
      >草稿审校</a>
    </p>

    <div class="k">来源证据</div>
    <ul v-if="evidence && evidence.length" class="ev-list">
      <li v-for="(ev, i) in evidence.slice(0, 8)" :key="i">
        <span v-if="ev.team" class="ev-team">{{ ev.team }}</span>
        <span>{{ ev.snippet || ev.quote || "（无摘要）" }}</span>
        <span v-if="ev.source_label" class="ev-meta">{{ ev.source_label }}</span>
      </li>
    </ul>
    <p v-else class="kg-evidence">
      {{ body || "无证据条目（published_json 未附 evidence）" }}
    </p>

    <p v-if="itemIds && itemIds.length" class="kg-footnote">
      item_ids · {{ itemIds.slice(0, 12).join(", ") }}
    </p>
    <p v-if="provenanceOk === false" class="kg-footnote warn">provenance_ok · false</p>
    <p v-else-if="provenanceOk === true" class="kg-footnote">provenance_ok · true</p>
    <p v-if="dataSource" class="kg-footnote">data_source · {{ dataSource }}</p>
  </div>
</template>

<style scoped>
a {
  color: var(--kg-brand, #174b3d);
  text-decoration: none;
}
a:hover {
  text-decoration: underline;
  text-underline-offset: 3px;
}
.review-link {
  margin-left: 10px;
  font-size: 12px;
}
.ev-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.ev-list li {
  font-size: 13px;
  line-height: 1.45;
  padding: 8px 10px;
  background: color-mix(in srgb, var(--kg-surface, #fff) 88%, var(--kg-ink, #111) 4%);
  border-radius: 6px;
}
.ev-team {
  display: inline-block;
  margin-right: 6px;
  font-size: 11px;
  font-weight: 650;
  opacity: 0.7;
}
.ev-meta {
  display: block;
  margin-top: 4px;
  font-size: 11px;
  opacity: 0.55;
  font-family: var(--kg-mono, ui-monospace, monospace);
}
.kg-footnote.warn {
  color: var(--kg-warn, #b45309);
}
</style>
