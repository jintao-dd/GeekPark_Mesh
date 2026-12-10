<script setup lang="ts">
defineProps<{
  issue?: string;
  issueLabel?: string;
  body?: string;
  dataSource?: string;
}>();
</script>

<template>
  <div class="evidence">
    <div class="k">来源期次</div>
    <p class="kg-mono">
      <a
        v-if="issue"
        :href="`/admin/issue/${encodeURIComponent(issue)}`"
      >{{ issueLabel || issue }}</a>
      <span v-else>—</span>
    </p>
    <div class="k">来源证据</div>
    <p class="kg-evidence">
      {{ body || "无正文摘要（derived from published_json.relations）" }}
    </p>
    <p v-if="dataSource" class="kg-footnote">data_source · {{ dataSource }}</p>
  </div>
</template>

<style scoped>
.evidence .k {
  margin-top: 0.85rem;
  font-size: 0.72rem;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  opacity: 0.55;
}
.kg-mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.85rem;
}
.kg-evidence {
  font-size: 0.88rem;
  line-height: 1.55;
  white-space: pre-wrap;
  opacity: 0.92;
}
.kg-footnote {
  margin-top: 0.6rem;
  font-size: 0.72rem;
  opacity: 0.5;
}
a {
  color: inherit;
}
</style>
