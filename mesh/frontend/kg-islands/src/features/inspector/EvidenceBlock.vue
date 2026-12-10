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
a {
  color: var(--kg-brand, #174b3d);
  text-decoration: none;
}
a:hover {
  text-decoration: underline;
  text-underline-offset: 3px;
}
</style>
