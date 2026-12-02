<script setup>
import { computed, onMounted, onUnmounted, ref } from "vue";
import {
  api,
  formatTime,
  navigate,
  progressPercent,
  stateLabels,
} from "../api";
const jobs = ref([]),
  total = ref(0),
  page = ref(1),
  loading = ref(false),
  error = ref("");
let timer,
  stopped = false;
const stats = computed(() => ({
  active: jobs.value.filter((j) => ["queued", "running"].includes(j.status))
    .length,
  done: jobs.value.filter((j) => j.status === "done").length,
  issues: jobs.value.reduce((sum, j) => sum + (j.issue_count || 0), 0),
}));
async function load(silent = false) {
  if (!silent) loading.value = true;
  try {
    const data = await api(`/jobs?limit=20&offset=${(page.value - 1) * 20}`);
    if (stopped) return;
    jobs.value = data.items;
    total.value = data.total;
    error.value = "";
  } catch (e) {
    error.value = e.message;
  } finally {
    loading.value = false;
  }
}
async function poll() {
  await load(true);
  if (!stopped) timer = setTimeout(poll, 5000);
}
onMounted(async () => {
  await load();
  if (!stopped) timer = setTimeout(poll, 5000);
});
onUnmounted(() => {
  stopped = true;
  clearTimeout(timer);
});
</script>

<template>
  <div class="page-heading">
    <div>
      <p class="eyebrow">REVIEW WORKSPACE</p>
      <h1>审核任务</h1>
      <p class="muted">从发现问题，到完成每一页的审校。</p>
    </div>
    <el-button type="primary" size="large" @click="navigate('/new')"
      >＋ 新建审核</el-button
    >
  </div>
  <div class="summary-grid">
    <div class="summary-card">
      <span>全部任务</span><strong>{{ total }}<small>个</small></strong>
    </div>
    <div class="summary-card">
      <span>本页审核中</span
      ><strong>{{ stats.active }}<small>个</small></strong>
    </div>
    <div class="summary-card">
      <span>本页已完成</span><strong>{{ stats.done }}<small>个</small></strong>
    </div>
    <div class="summary-card">
      <span>本页发现问题</span
      ><strong>{{ stats.issues }}<small>条</small></strong>
    </div>
  </div>
  <section class="surface task-table" v-loading="loading">
    <div class="section-toolbar">
      <h2>
        任务记录 <span class="subtle-count">{{ total }}</span>
      </h2>
      <el-button text @click="load()">刷新列表</el-button>
    </div>
    <el-alert
      v-if="error"
      :title="error"
      type="error"
      :closable="false"
      show-icon
    />
    <el-table
      :data="jobs"
      @row-click="(row) => navigate(`/jobs/${row.id}`)"
      row-class-name="clickable-row"
      empty-text="还没有审核任务，点击「新建审核」开始"
    >
      <el-table-column label="任务名称" min-width="260"
        ><template #default="{ row }"
          ><span class="task-title">{{ row.title }}</span>
          <div class="table-subtitle">
            {{ row.id.slice(0, 8).toUpperCase() }}
          </div></template
        ></el-table-column
      >
      <el-table-column label="课件数" width="90"
        ><template #default="{ row }">{{
          row.courseware_count ?? "—"
        }}</template></el-table-column
      >
      <el-table-column label="状态" width="120"
        ><template #default="{ row }"
          ><span class="status-pill" :class="row.status"
            ><i />{{ stateLabels[row.status] || "未知" }}</span
          ></template
        ></el-table-column
      >
      <el-table-column label="进度" min-width="140"
        ><template #default="{ row }"
          ><el-progress
            :percentage="progressPercent(row)"
            :stroke-width="5" /></template
      ></el-table-column>
      <el-table-column label="问题数" width="90"
        ><template #default="{ row }"
          ><b>{{ row.issue_count ?? 0 }}</b></template
        ></el-table-column
      >
      <el-table-column label="创建时间" min-width="180"
        ><template #default="{ row }">{{
          formatTime(row.created_at)
        }}</template></el-table-column
      >
      <el-table-column width="50"
        ><template #default>↗</template></el-table-column
      >
    </el-table>
    <div class="table-footer">
      <span class="muted">点击任务，进入逐页审核</span
      ><el-pagination
        v-model:current-page="page"
        :page-size="20"
        :total="total"
        layout="prev, pager, next"
        @current-change="load()"
      />
    </div>
  </section>
</template>
