<script setup lang="ts">
import type { GraphSummary } from "@/features/graph/types";
import type { ExploreHistoryEntry } from "./inspectorTypes";

defineProps<{
  summary: GraphSummary;
  history: ExploreHistoryEntry[];
}>();

const emit = defineEmits<{
  focus: [id: string];
}>();

function barPct(value: number, max: number) {
  return max ? Math.max(4, Math.round((value / max) * 100)) : 0;
}
</script>

<template>
  <div>
    <div class="kg-detail-head">
      <div class="k" style="margin-top: 0">图谱概览</div>
      <h3>当前探索视图</h3>
      <p class="kg-lead">企业知识关系子图 · 边来自已上线周报派生</p>
    </div>

    <div class="kg-stat-strip">
      <div><b>{{ summary.nodeCount || 0 }}</b><span>节点</span></div>
      <div><b>{{ summary.edgeCount || 0 }}</b><span>关系</span></div>
      <div><b>{{ summary.liveNodes || 0 }}</b><span>live</span></div>
      <div><b>{{ summary.derivedNodes || 0 }}</b><span>derived</span></div>
    </div>

    <div class="k">实体类型分布</div>
    <div class="kg-dist">
      <div
        v-for="x in (summary.kindDist || []).slice(0, 6)"
        :key="x.id"
        class="kg-dist-row"
      >
        <div class="kg-dist-meta"><span>{{ x.id }}</span><b>{{ x.value }}</b></div>
        <div class="kg-dist-track">
          <i
            :style="{
              width:
                barPct(
                  x.value,
                  Math.max(1, ...(summary.kindDist || []).map((d) => d.value)),
                ) + '%',
              background: x.color || '#5D9277',
            }"
          />
        </div>
      </div>
      <p v-if="!(summary.kindDist || []).length" class="kg-muted kg-sm">暂无</p>
    </div>

    <div class="k">关系类型分布</div>
    <div class="kg-dist">
      <div
        v-for="x in (summary.relDist || []).slice(0, 6)"
        :key="x.id"
        class="kg-dist-row"
      >
        <div class="kg-dist-meta"><span>{{ x.id }}</span><b>{{ x.value }}</b></div>
        <div class="kg-dist-track">
          <i
            :style="{
              width:
                barPct(
                  x.value,
                  Math.max(1, ...(summary.relDist || []).map((d) => d.value)),
                ) + '%',
              background: '#7BA88A',
            }"
          />
        </div>
      </div>
      <p v-if="!(summary.relDist || []).length" class="kg-muted kg-sm">暂无</p>
    </div>

    <div class="k">最近探索</div>
    <ul v-if="history.length" class="kg-hist">
      <li v-for="h in history" :key="h.id">
        <button type="button" @click="emit('focus', h.id)">{{ h.name }}</button>
        <span class="kg-muted">{{ h.kind || "" }}</span>
      </li>
    </ul>
    <p v-else class="kg-muted kg-sm">选择节点后会记录在此，便于回看。</p>
    <p class="kg-footnote">
      点击画布空白可回到概览。数据标注 live / derived，不含 mock 伪装。
    </p>
  </div>
</template>
