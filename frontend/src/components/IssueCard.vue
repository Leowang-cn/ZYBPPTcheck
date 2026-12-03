<script setup>
import { computed, onUnmounted, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import {
  api,
  categories,
  confirmLabels,
  reportError,
  severityLabels,
} from "../api";
import { confidenceValue, sourceBadges } from "../review";
const props = defineProps({
  issue: { type: Object, required: true },
  active: Boolean,
  highlighted: Boolean,
  primaryModel: { type: String, default: "" },
  secondaryModel: { type: String, default: "" },
  renderWarning: { type: String, default: "" },
});
const badges = computed(() =>
  sourceBadges(props.issue, props.primaryModel, props.secondaryModel),
);
const editableCategories = computed(() =>
  [...new Set([...categories, props.issue.category])],
);
const emit = defineEmits(["select", "hover", "saved", "editing"]);
const editing = ref(false),
  saving = ref(false),
  draft = ref({}),
  note = ref(props.issue.reviewer_note || "");
watch(
  () => props.issue.reviewer_note,
  (value) => {
    if (!saving.value) note.value = value || "";
  },
);
watch(editing, (value) => emit("editing", value));
onUnmounted(() => emit("editing", false));
function edit() {
  draft.value = Object.fromEntries(
    [
      "category",
      "severity",
      "original_text",
      "problem",
      "reason",
      "suggestion",
    ].map((key) => [key, props.issue[key] || ""]),
  );
  editing.value = true;
}
async function patch(data, message) {
  if (saving.value) return false;
  saving.value = true;
  try {
    const issue = await api(`/issues/${props.issue.id}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    });
    emit("saved", issue);
    if (message) ElMessage.success(message);
    return true;
  } catch (e) {
    reportError(e);
    return false;
  } finally {
    saving.value = false;
  }
}
async function save() {
  if (await patch(draft.value, "审核意见已保存")) editing.value = false;
}
async function confirm(state) {
  await patch({ confirm_state: state });
}
defineExpose({ confirm, isEditing: () => editing.value });
</script>

<template>
  <article
    class="issue-card"
    :class="{
      active,
      highlighted,
      resolved: issue.confirm_state === 'confirmed',
      ignored: issue.confirm_state === 'ignored',
    }"
    :id="`issue-${issue.id}`"
    tabindex="0"
    @click="emit('select', issue)"
    @focus="emit('select', issue)"
    @mouseenter="emit('hover', issue.id)"
    @mouseleave="emit('hover', '')"
  >
    <div class="issue-card-header">
      <span class="issue-number">{{ String(issue.seq).padStart(2, "0") }}</span
      ><span class="issue-category">{{ issue.category }}</span
      ><span class="severity-tag" :class="issue.severity"
        >{{ severityLabels[issue.severity] || issue.severity }}风险</span
      ><el-button
        class="edit-issue-button"
        text
        size="small"
        :disabled="saving"
        @click.stop="editing ? (editing = false) : edit()"
        >{{ editing ? "取消" : "编辑" }}</el-button
      >
    </div>
    <div class="issue-tags">
      <span
        v-for="badge in badges"
        :key="badge.kind"
        class="source-tag"
        :class="badge.kind"
        :title="badge.title"
        >{{ badge.label }}</span
      ><span class="confidence-tag" title="模型自评，仅供参考；不用于过滤"
        >可信度 {{ confidenceValue(issue).toFixed(1) }}</span
      >
      <span v-if="issue.confirm_state !== 'pending'" class="resolution-tag"
        >{{ issue.confirm_state === "confirmed" ? "✓" : "−" }}
        {{ confirmLabels[issue.confirm_state] }}</span
      ><span v-if="issue.edited_by_user" class="modified-tag">已修改</span
      ><span v-if="!issue.bbox?.length" class="whole-page-tag">整页问题</span>
    </div>
    <p v-if="renderWarning" class="issue-render-warning" role="note">
      {{ renderWarning }}
    </p>
    <el-form
      v-if="editing"
      label-position="top"
      size="small"
      class="inline-edit-form"
      @click.stop
    >
      <div class="form-two-columns">
        <el-form-item label="类别"
          ><el-select v-model="draft.category"
            ><el-option
              v-for="category in editableCategories"
              :key="category"
              :label="category"
              :value="category" /></el-select></el-form-item
        ><el-form-item label="严重度"
          ><el-select v-model="draft.severity"
            ><el-option
              v-for="(label, value) in severityLabels"
              :key="value"
              :label="label"
              :value="value" /></el-select
        ></el-form-item>
      </div>
      <el-form-item
        v-for="[field, label] in [
          ['original_text', '原文'],
          ['problem', '问题说明'],
          ['reason', '原因'],
          ['suggestion', '建议修改'],
        ]"
        :key="field"
        :label="label"
        ><el-input
          v-model="draft[field]"
          type="textarea"
          :autosize="{ minRows: 2, maxRows: 6 }"
          maxlength="2000"
          show-word-limit
      /></el-form-item>
      <el-button type="primary" :loading="saving" @click.stop="save"
        >保存修改</el-button
      >
    </el-form>
    <div v-else class="issue-body">
      <div v-if="issue.original_text" class="original-text">
        <span>原文</span>
        <p>{{ issue.original_text }}</p>
      </div>
      <dl>
        <template
          v-for="[field, label] in [
            ['problem', '问题'],
            ['reason', '原因'],
            ['suggestion', '建议'],
          ]"
          :key="field"
          ><dt>{{ label }}</dt>
          <dd :class="{ suggestion: field === 'suggestion' }">
            {{ issue[field] || "—" }}
          </dd></template
        >
      </dl>
      <p v-if="issue.evidence" class="issue-evidence">
        <span>依据</span> {{ issue.evidence }}
      </p>
    </div>
    <div class="review-note" @click.stop>
      <el-input
        v-model="note"
        type="textarea"
        :autosize="{ minRows: 1, maxRows: 4 }"
        maxlength="2000"
        placeholder="添加审核备注…"
        :aria-label="`问题 ${issue.seq} 的审核备注`"
      /><el-button
        v-if="note !== (issue.reviewer_note || '')"
        text
        size="small"
        type="primary"
        :loading="saving"
        @click="patch({ reviewer_note: note }, '备注已保存')"
        >保存备注</el-button
      >
    </div>
    <div class="issue-actions" @click.stop>
      <template v-if="issue.confirm_state === 'pending'"
        ><el-button
          size="small"
          type="primary"
          plain
          :disabled="saving"
          @click="confirm('confirmed')"
          >✓ 确认</el-button
        ><el-button size="small" :disabled="saving" @click="confirm('ignored')"
          >忽略</el-button
        ></template
      ><template v-else
        ><span class="tiny muted">{{ confirmLabels[issue.confirm_state] }}</span
        ><el-button
          size="small"
          text
          :disabled="saving"
          @click="confirm('pending')"
          >撤销</el-button
        ></template
      >
    </div>
  </article>
</template>
