<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref } from "vue";
import { ElMessage } from "element-plus";
import IssueCard from "../components/IssueCard.vue";
import {
  api,
  categories,
  confirmLabels,
  download,
  navigate,
  progressPercent,
  reportError,
  safeError,
  severityLabels,
  stateLabels,
} from "../api";
import { compareIssues, matchesSource } from "../review";
const props = defineProps({ jobId: { type: String, required: true } });
const job = ref(null),
  pageLists = ref({}),
  currentPage = ref(null),
  selectedPageId = ref(""),
  loading = ref(true),
  pageLoading = ref(false),
  error = ref("");
const categoryFilter = ref(""),
  sourceFilter = ref(""),
  stateFilter = ref(""),
  editedFilter = ref(""),
  activeIssueId = ref(""),
  hoveredIssueId = ref(""),
  imageKind = ref("original"),
  zoom = ref("fit"),
  imageError = ref(false);
const onlyConfirmed = ref(false),
  exporting = ref(""),
  addDialog = ref(false),
  adding = ref(false),
  imageViewport = ref(null),
  imageStage = ref(null),
  issueRefs = new Map(),
  editingIds = new Set();
const addForm = ref({
  category: "其他",
  severity: "medium",
  original_text: "",
  problem: "",
  reason: "",
  suggestion: "",
});
let stopped = false,
  timer,
  pageRequest = 0;
const allPages = computed(() =>
  (job.value?.coursewares || []).flatMap((courseware) =>
    (pageLists.value[courseware.id] || []).map((page) => ({
      ...page,
      coursewareName: courseware.display_name,
    })),
  ),
);
const currentPosition = computed(() =>
  allPages.value.findIndex((page) => page.id === selectedPageId.value),
);
const currentName = computed(
  () => allPages.value[currentPosition.value]?.coursewareName || "",
);
const primaryModel = computed(
  () => currentPage.value?.review_models?.primary || job.value?.review_model || "",
);
const secondaryModel = computed(
  () => currentPage.value?.review_models?.secondary || "",
);
const filteredIssues = computed(() =>
  (currentPage.value?.issues || []).filter(
    (issue) =>
      (!categoryFilter.value || issue.category === categoryFilter.value) &&
      matchesSource(
        issue, sourceFilter.value, primaryModel.value, secondaryModel.value,
      ) &&
      (!stateFilter.value || issue.confirm_state === stateFilter.value) &&
      (!editedFilter.value ||
        Boolean(issue.edited_by_user) === (editedFilter.value === "yes")),
  ).sort(compareIssues),
);
const categoryOptions = computed(() => [
  ...new Set([
    ...categories,
    ...(currentPage.value?.issues || []).map((i) => i.category),
  ]),
]);
const confirmedCount = computed(
  () =>
    (currentPage.value?.issues || []).filter(
      (i) => i.confirm_state === "confirmed",
    ).length,
);
const taskError = computed(() => {
  const errors = [
    job.value?.error,
    ...(job.value?.coursewares || []).map((c) => c.error),
  ].filter(Boolean);
  if (errors.some((e) => /cookie_invalid|Cookie 已失效/.test(e)))
    return "Cookie 已失效，请重新提交";
  if (errors.some((e) => /render_unavailable|render_timeout|渲染服务/.test(e)))
    return "渲染服务不可达或配置异常，请检查渲染服务配置后重试";
  if (errors.length || ["failed", "partial"].includes(job.value?.status))
    return "部分课件或页面审核失败，请检查服务配置并重新提交";
  return "";
});
const boxes = computed(() =>
  filteredIssues.value.flatMap((issue) =>
    (issue.bbox || [])
      .filter((b) => Array.isArray(b) && b.length === 4)
      .map((bbox, index) => ({ issue, bbox, key: `${issue.id}-${index}` })),
  ),
);
const imageSource = computed(() =>
  currentPage.value
    ? imageKind.value === "annotated"
      ? currentPage.value.annotated_image_url
      : currentPage.value.image_url
    : "",
);
const stageStyle = computed(() =>
  zoom.value === "fit"
    ? { width: "100%" }
    : {
        width: `${((currentPage.value?.width || 1280) * Number(zoom.value)) / 100}px`,
      },
);
async function loadJob(initial = false) {
  try {
    const data = await api(`/jobs/${props.jobId}`);
    const entries = await Promise.all(
      (data.coursewares || []).map(async (c) => [
        c.id,
        (await api(`/coursewares/${c.id}/pages`)).items,
      ]),
    );
    if (stopped) return;
    job.value = data;
    pageLists.value = Object.fromEntries(entries);
    error.value = "";
    if (!selectedPageId.value && allPages.value.length)
      await selectPage(allPages.value[0].id);
    else if (
      selectedPageId.value &&
      currentPage.value &&
      ["queued", "running"].includes(currentPage.value.status) &&
      !editingIds.size
    )
      await selectPage(selectedPageId.value, true);
  } catch (e) {
    error.value = e.message;
  } finally {
    if (initial) loading.value = false;
  }
}
async function poll() {
  await loadJob();
  if (!stopped)
    timer = setTimeout(
      poll,
      ["queued", "running"].includes(job.value?.status) ? 2500 : 10000,
    );
}
async function selectPage(id, quiet = false) {
  if (!id) return;
  const request = ++pageRequest;
  if (!quiet) {
    if (selectedPageId.value !== id) currentPage.value = null;
    selectedPageId.value = id;
    pageLoading.value = true;
    imageError.value = false;
    activeIssueId.value = "";
    editingIds.clear();
  }
  try {
    const data = await api(`/pages/${id}`);
    if (stopped || request !== pageRequest) return;
    currentPage.value = data;
    selectedPageId.value = id;
    if (!quiet) {
      activeIssueId.value = filteredIssues.value[0]?.id || "";
      if (imageViewport.value) imageViewport.value.scrollTo(0, 0);
    }
  } catch (e) {
    reportError(e);
  } finally {
    if (request === pageRequest) pageLoading.value = false;
  }
}
function turnPage(offset) {
  const page = allPages.value[currentPosition.value + offset];
  if (page) selectPage(page.id);
}
async function selectIssue(issue, scrollCard = false) {
  activeIssueId.value = issue.id;
  await nextTick();
  const rect = document.getElementById(`box-${issue.id}-0`);
  rect?.scrollIntoView({
    behavior: "smooth",
    block: "nearest",
    inline: "nearest",
  });
  if (scrollCard)
    document
      .getElementById(`issue-${issue.id}`)
      ?.scrollIntoView({ behavior: "smooth", block: "nearest" });
}
async function savedIssue(issue) {
  if (!currentPage.value || currentPage.value.id !== issue.page_id) return;
  const index = currentPage.value.issues.findIndex((i) => i.id === issue.id);
  if (index < 0) currentPage.value.issues.push(issue);
  else currentPage.value.issues[index] = issue;
  const entry = allPages.value.find((p) => p.id === issue.page_id);
  const pages = entry && pageLists.value[issue.courseware_id];
  const listPage = pages?.find((p) => p.id === issue.page_id);
  if (listPage) {
    listPage.issue_count = currentPage.value.issues.length;
    listPage.confirmed_count = confirmedCount.value;
  }
  await loadJob();
}
function handleEditing(id, editing) {
  editing ? editingIds.add(id) : editingIds.delete(id);
}
async function keyboard(event) {
  if (
    event.defaultPrevented ||
    event.ctrlKey ||
    event.metaKey ||
    event.altKey ||
    addDialog.value ||
    editingIds.size
  )
    return;
  const target = event.target;
  if (
    target?.closest(
      'input, textarea, select, [contenteditable="true"], [role="combobox"], [role="dialog"]',
    )
  )
    return;
  const key = event.key.toLowerCase();
  if (["j", "k"].includes(key)) {
    event.preventDefault();
    const index = filteredIssues.value.findIndex(
      (i) => i.id === activeIssueId.value,
    );
    const next =
      filteredIssues.value[
        Math.max(
          0,
          Math.min(
            filteredIssues.value.length - 1,
            index + (key === "j" ? 1 : -1),
          ),
        )
      ];
    if (next) selectIssue(next, true);
  } else if (["y", "n"].includes(key)) {
    event.preventDefault();
    await issueRefs
      .get(activeIssueId.value)
      ?.confirm(key === "y" ? "confirmed" : "ignored");
  } else if (key === "arrowleft" || key === "arrowright") {
    event.preventDefault();
    turnPage(key === "arrowleft" ? -1 : 1);
  }
}
async function exportFile(kind) {
  exporting.value = kind;
  try {
    await download(
      `/jobs/${props.jobId}/export/${kind === "csv" ? "issues.csv" : "images.zip"}?only_confirmed=${onlyConfirmed.value}`,
      `${job.value.title}-${kind === "csv" ? "审核意见.csv" : "课件图片.zip"}`,
    );
  } catch (e) {
    reportError(e);
  } finally {
    exporting.value = "";
  }
}
function openAdd() {
  addForm.value = {
    category: "其他",
    severity: "medium",
    original_text: "",
    problem: "",
    reason: "",
    suggestion: "",
  };
  addDialog.value = true;
}
async function addIssue() {
  if (!addForm.value.problem.trim()) return ElMessage.warning("请填写问题说明");
  adding.value = true;
  try {
    const issue = await api(`/pages/${selectedPageId.value}/issues`, {
      method: "POST",
      body: JSON.stringify(addForm.value),
    });
    addDialog.value = false;
    await savedIssue(issue);
    await selectIssue(issue, true);
    ElMessage.success("问题已添加");
  } catch (e) {
    reportError(e);
  } finally {
    adding.value = false;
  }
}
onMounted(async () => {
  window.addEventListener("keydown", keyboard);
  await loadJob(true);
  if (!stopped) timer = setTimeout(poll, 2500);
});
onUnmounted(() => {
  stopped = true;
  clearTimeout(timer);
  window.removeEventListener("keydown", keyboard);
});
</script>

<template>
  <div v-loading="loading" class="review-workspace">
    <el-alert
      v-if="error"
      :title="error"
      type="error"
      :closable="false"
      show-icon
      class="detail-alert"
      ><template #default
        ><el-button text @click="loadJob()">重新加载</el-button
        ><el-button text @click="navigate('/jobs')"
          >返回任务列表</el-button
        ></template
      ></el-alert
    >
    <template v-if="job">
      <div class="review-topbar">
        <div class="review-job-heading">
          <a href="#/jobs" class="back-link" aria-label="返回任务列表">←</a>
          <div>
            <h1 :title="job.title">{{ job.title }}</h1>
            <div class="job-meta">
              <span class="status-pill" :class="job.status"
                ><i />{{ stateLabels[job.status] || "未知" }}</span
              ><span>{{ job.coursewares.length }} 个课件</span
              ><span>{{ job.issue_count ?? 0 }} 条问题</span>
            </div>
          </div>
        </div>
        <div class="export-tools">
          <el-checkbox v-model="onlyConfirmed">仅导出已确认</el-checkbox
          ><el-button
            :loading="exporting === 'zip'"
            :disabled="!!exporting"
            @click="exportFile('zip')"
            >↓ 导出图片包</el-button
          ><el-button
            type="primary"
            :loading="exporting === 'csv'"
            :disabled="!!exporting"
            @click="exportFile('csv')"
            >↓ 导出 CSV</el-button
          >
        </div>
      </div>
      <div class="job-progress">
        <el-progress
          :percentage="progressPercent(job)"
          :stroke-width="3"
          :show-text="false"
        /><span
          >{{ progressPercent(job) }}% ·
          {{
            ["queued", "running"].includes(job.status)
              ? "正在处理课件，页面将自动更新"
              : "可继续修改并确认审核意见"
          }}</span
        >
      </div>
      <el-alert
        v-if="taskError"
        :title="taskError"
        type="error"
        :closable="false"
        show-icon
        class="detail-alert"
        ><template #default
          ><el-button text @click="navigate('/new')"
            >重新提交审核 →</el-button
          ></template
        ></el-alert
      >
      <div class="review-filters">
        <div class="filter-controls">
          <span class="filter-label">筛选意见</span
          ><el-select
            v-model="categoryFilter"
            clearable
            placeholder="全部类别"
            aria-label="按类别筛选"
            ><el-option
              v-for="category in categoryOptions"
              :key="category"
              :value="category"
              :label="category" /></el-select
          ><el-select
            v-model="sourceFilter"
            clearable
            placeholder="全部来源"
            aria-label="按来源筛选"
            ><el-option label="双模型" value="dual" /><el-option
              label="模型A" value="model_a" /><el-option
              label="模型B" value="model_b" /><el-option
              label="规则" value="rule" /><el-option
              label="手动" value="manual"
          /></el-select
          ><el-select
            v-model="stateFilter"
            clearable
            placeholder="全部确认状态"
            aria-label="按确认状态筛选"
            ><el-option
              v-for="(label, state) in confirmLabels"
              :key="state"
              :value="state"
              :label="label" /></el-select
          ><el-select
            v-model="editedFilter"
            clearable
            placeholder="全部修改状态"
            aria-label="按修改状态筛选"
            ><el-option label="已修改" value="yes" /><el-option
              label="未修改"
              value="no"
          /></el-select>
        </div>
        <span class="shortcut-hint"
          ><kbd>J</kbd><kbd>K</kbd> 切换意见 <kbd>Y</kbd> 确认 <kbd>N</kbd> 忽略
          <kbd>←</kbd><kbd>→</kbd> 翻页</span
        >
      </div>
      <div class="review-columns">
        <aside class="page-sidebar">
          <div class="panel-heading">
            <h2>课件页面</h2>
            <span>{{ allPages.length }} 页</span>
          </div>
          <div class="page-sidebar-scroll">
            <details
              v-for="courseware in job.coursewares"
              :key="courseware.id"
              open
              class="courseware-group"
            >
              <summary :title="courseware.display_name">
                <span class="courseware-file-icon">▤</span
                ><span>{{ courseware.display_name }}</span
                ><small>{{ courseware.page_count }} 页</small>
              </summary>
              <div
                v-if="!pageLists[courseware.id]?.length"
                class="sidebar-empty"
              >
                {{ stateLabels[courseware.status] || "等待页面" }}
              </div>
              <button
                v-for="page in pageLists[courseware.id] || []"
                :key="page.id"
                class="page-row"
                :class="{
                  selected: page.id === selectedPageId,
                  failed: page.status === 'failed',
                }"
                @click="selectPage(page.id)"
              >
                <span class="page-label"
                  ><span class="page-indicator" />第 {{ page.index }} 页</span
                ><span class="page-badges"
                  ><span
                    :class="{ 'has-issues': page.issue_count }"
                    :title="`${page.issue_count} 条问题`"
                    >{{ page.issue_count }}</span
                  ><span
                    class="confirmed-badge"
                    :title="`${page.confirmed_count || 0} 条已确认`"
                    >✓ {{ page.confirmed_count || 0 }}</span
                  ></span
                >
              </button>
            </details>
          </div>
          <div class="sidebar-legend">
            <span>数字：问题数</span><span>✓：已确认</span>
          </div>
        </aside>
        <section class="image-panel" v-loading="pageLoading">
          <div class="image-toolbar">
            <div class="image-page-title">
              <strong>{{
                currentPage ? `第 ${currentPage.index} 页` : "课件预览"
              }}</strong
              ><span :title="currentName">{{ currentName }}</span>
            </div>
            <el-radio-group
              v-model="imageKind"
              size="small"
              @change="imageError = false"
              ><el-radio-button value="original">原图</el-radio-button
              ><el-radio-button value="annotated"
                >标注图</el-radio-button
              ></el-radio-group
            >
          </div>
          <el-alert
            v-if="currentPage?.render_warning"
            :title="currentPage.render_warning"
            type="warning"
            :closable="false"
            show-icon
            class="page-render-warning"
          />
          <div v-if="currentPage" class="image-subtoolbar">
            <span>{{ currentPage.width }} × {{ currentPage.height }}</span
            ><el-select v-model="zoom" size="small" aria-label="图片缩放"
              ><el-option label="适应宽度" value="fit" /><el-option
                label="50%"
                value="50" /><el-option label="75%" value="75" /><el-option
                label="100%"
                value="100" /><el-option label="150%" value="150"
            /></el-select>
          </div>
          <div ref="imageViewport" class="image-viewport">
            <template v-if="currentPage"
              ><div v-if="imageError" class="image-error">
                <span>图片暂时无法加载</span
                ><el-button
                  text
                  @click="
                    imageError = false;
                    selectPage(selectedPageId, true);
                  "
                  >重新加载</el-button
                >
              </div>
              <div
                v-else
                ref="imageStage"
                class="image-stage"
                :style="stageStyle"
              >
                <img
                  :src="imageSource"
                  :alt="`${currentName} 第 ${currentPage.index} 页`"
                  @error="imageError = true"
                /><svg
                  :viewBox="`0 0 ${currentPage.width} ${currentPage.height}`"
                  class="bbox-overlay"
                  aria-label="问题位置"
                >
                  <g v-for="box in boxes" :key="box.key">
                    <rect
                      :id="`box-${box.key}`"
                      :x="box.bbox[0]"
                      :y="box.bbox[1]"
                      :width="Math.max(1, box.bbox[2] - box.bbox[0])"
                      :height="Math.max(1, box.bbox[3] - box.bbox[1])"
                      :class="{
                        selected: box.issue.id === activeIssueId,
                        hovered: box.issue.id === hoveredIssueId,
                        confirmed: box.issue.confirm_state === 'confirmed',
                        ignored: box.issue.confirm_state === 'ignored',
                      }"
                      tabindex="0"
                      role="button"
                      :aria-label="`问题 ${box.issue.seq}：${box.issue.problem}`"
                      @mouseenter="hoveredIssueId = box.issue.id"
                      @mouseleave="hoveredIssueId = ''"
                      @click="selectIssue(box.issue, true)"
                      @keydown.enter.prevent="selectIssue(box.issue, true)"
                    />
                    <text
                      v-if="
                        box.issue.id === activeIssueId ||
                        box.issue.id === hoveredIssueId
                      "
                      :x="box.bbox[0] + 5"
                      :y="Math.max(20, box.bbox[1] - 8)"
                      class="bbox-label"
                    >
                      {{ box.issue.seq }}
                    </text>
                  </g>
                </svg>
              </div></template
            >
            <div v-else class="preview-empty">
              <span class="empty-icon">▤</span>
              <h3>等待页面准备就绪</h3>
              <p>渲染完成后，课件页面将在这里显示。</p>
            </div>
          </div>
          <div class="page-turner">
            <el-button
              text
              :disabled="currentPosition <= 0"
              @click="turnPage(-1)"
              >← 上一页</el-button
            ><span
              >{{ currentPosition >= 0 ? currentPosition + 1 : 0 }} /
              {{ allPages.length }}</span
            ><el-button
              text
              :disabled="currentPosition >= allPages.length - 1"
              @click="turnPage(1)"
              >下一页 →</el-button
            >
          </div>
        </section>
        <aside class="issues-panel">
          <div class="panel-heading">
            <h2>
              审核意见
              <span class="subtle-count">{{ filteredIssues.length }}</span>
            </h2>
            <el-button
              text
              type="primary"
              :disabled="currentPage?.status !== 'done'"
              @click="openAdd"
              >＋ 添加问题</el-button
            >
          </div>
          <div class="issues-progress" v-if="currentPage">
            <span>本页 {{ currentPage.issues.length }} 条意见</span
            ><span>已确认 {{ confirmedCount }} 条</span>
          </div>
          <div class="issues-scroll">
            <el-alert
              v-if="currentPage?.error"
              :title="safeError(currentPage.error)"
              type="error"
              show-icon
              :closable="false"
            /><IssueCard
              v-for="issue in filteredIssues"
              :key="issue.id"
              :ref="
                (el) =>
                  el ? issueRefs.set(issue.id, el) : issueRefs.delete(issue.id)
              "
              :issue="issue"
              :active="activeIssueId === issue.id"
              :highlighted="hoveredIssueId === issue.id"
              :primary-model="primaryModel"
              :secondary-model="secondaryModel"
              :render-warning="currentPage?.render_warning || ''"
              @select="selectIssue"
              @hover="(id) => (hoveredIssueId = id)"
              @saved="savedIssue"
              @editing="(value) => handleEditing(issue.id, value)"
            />
            <div v-if="!filteredIssues.length" class="issues-empty">
              <span class="empty-check">✓</span>
              <h3>
                {{
                  currentPage?.issues.length
                    ? "没有符合筛选的意见"
                    : currentPage?.status === "done"
                      ? "本页暂无审核意见"
                      : "等待审核结果"
                }}
              </h3>
              <p>
                {{
                  currentPage?.status === "done"
                    ? "仍可手动补充发现的问题。"
                    : "审核结果将在完成后自动显示。"
                }}
              </p>
              <el-button
                v-if="categoryFilter || sourceFilter || stateFilter || editedFilter"
                text
                type="primary"
                @click="
                  categoryFilter = '';
                  sourceFilter = '';
                  stateFilter = '';
                  editedFilter = '';
                "
                >清除筛选</el-button
              >
            </div>
          </div>
        </aside>
      </div>
    </template>
    <el-dialog
      v-model="addDialog"
      title="手动添加问题"
      width="560px"
      :close-on-click-modal="false"
      ><p class="muted dialog-intro">
        新增意见将标记为手动添加；没有定位框的意见显示为整页问题。
      </p>
      <el-form label-position="top"
        ><div class="form-two-columns">
          <el-form-item label="类别"
            ><el-select v-model="addForm.category"
              ><el-option
                v-for="category in categories"
                :key="category"
                :value="category"
                :label="category" /></el-select></el-form-item
          ><el-form-item label="严重度"
            ><el-select v-model="addForm.severity"
              ><el-option
                v-for="(label, value) in severityLabels"
                :key="value"
                :value="value"
                :label="label" /></el-select
          ></el-form-item>
        </div>
        <el-form-item
          v-for="[field, label] in [
            ['original_text', '原文'],
            ['problem', '问题说明（必填）'],
            ['reason', '原因'],
            ['suggestion', '建议修改'],
          ]"
          :key="field"
          :label="label"
          ><el-input
            v-model="addForm[field]"
            type="textarea"
            :rows="2"
            maxlength="2000"
            show-word-limit /></el-form-item></el-form
      ><template #footer
        ><el-button @click="addDialog = false">取消</el-button
        ><el-button type="primary" :loading="adding" @click="addIssue"
          >添加问题</el-button
        ></template
      ></el-dialog
    >
  </div>
</template>
