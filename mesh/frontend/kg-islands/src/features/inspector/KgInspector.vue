<script setup lang="ts">
import { computed } from "vue";
import { KgEmptyState, KgLoadingState } from "@/components/ui";
import type { InspectorActions, InspectorTarget, ExploreHistoryEntry } from "./inspectorTypes";
import EntityInspector from "./EntityInspector.vue";
import RelationInspector from "./RelationInspector.vue";
import InspectorOverview from "./InspectorOverview.vue";
import EvidenceBlock from "./EvidenceBlock.vue";

const props = defineProps<{
  target: InspectorTarget;
  history?: ExploreHistoryEntry[];
  actions?: InspectorActions;
  enterClass?: boolean;
}>();

const kind = computed(() => props.target.kind);
</script>

<template>
  <div class="kg-inspector-root" :class="{ 'is-enter': enterClass }" data-kg-inspector>
    <Transition name="kg-m-fade" mode="out-in">
      <div :key="kind + ('id' in target ? target.id : '')" class="kg-detail-card">
        <KgEmptyState
          v-if="target.kind === 'none'"
          title="未选择"
          hint="点击节点或关系查看详情，或留空查看概览。"
        />

        <InspectorOverview
          v-else-if="target.kind === 'overview'"
          :summary="target.summary"
          :history="history || []"
          @focus="actions?.onFocusHistory?.($event)"
        />

        <EntityInspector
          v-else-if="target.kind === 'entity'"
          :id="target.id"
          :data="target.data"
          :loading="target.loading"
          :error="target.error"
          @expand="actions?.onExpandEntity?.($event)"
          @collapse="actions?.onCollapseEntity?.($event)"
          @open-relation="actions?.onOpenRelation?.($event)"
        />

        <RelationInspector
          v-else-if="target.kind === 'relation'"
          :id="target.id"
          :data="target.data"
          :loading="target.loading"
          :error="target.error"
          @open-entity="actions?.onOpenEntity?.($event)"
          @highlight="actions?.onHighlightRelation?.($event)"
          @path-ends="(a, b) => actions?.onPathEnds?.(a, b)"
        />

        <div v-else-if="target.kind === 'evidence'">
          <KgLoadingState v-if="target.loading" label="加载证据…" />
          <template v-else>
            <div class="k">证据</div>
            <p v-if="target.error" class="kg-err">{{ target.error }}</p>
            <EvidenceBlock
              :issue="target.issue"
              :issue-label="target.issueLabel"
              :body="target.body"
              :data-source="target.dataSource"
            />
          </template>
        </div>
      </div>
    </Transition>
  </div>
</template>

<style scoped>
.kg-inspector-root {
  min-height: 0;
}
.kg-detail-card {
  min-height: 120px;
}
.k {
  font-size: 0.72rem;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  opacity: 0.55;
}
.kg-err {
  color: #e8b4a0;
  font-size: 0.82rem;
}
.is-enter {
  animation: kg-insp-enter 280ms var(--kg-ease-out, cubic-bezier(0.16, 1, 0.3, 1));
}
@keyframes kg-insp-enter {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}
@media (prefers-reduced-motion: reduce) {
  .is-enter {
    animation: none;
  }
}
</style>
