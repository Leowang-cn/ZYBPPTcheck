<script setup>
import { computed, onMounted, onUnmounted, ref } from "vue";
import JobsView from "./views/JobsView.vue";
import NewJobView from "./views/NewJobView.vue";
import JobDetailView from "./views/JobDetailView.vue";
import TemplatesView from "./views/TemplatesView.vue";
const route = ref(location.hash.slice(1) || "/jobs");
function updateRoute() {
  route.value = location.hash.slice(1) || "/jobs";
}
onMounted(() => window.addEventListener("hashchange", updateRoute));
onUnmounted(() => window.removeEventListener("hashchange", updateRoute));
const jobId = computed(() => route.value.match(/^\/jobs\/([^/]+)$/)?.[1]);
</script>

<template>
  <div class="app-shell">
    <header class="app-header">
      <a class="brand" href="#/jobs"
        ><span class="brand-icon">校</span
        ><span>课件审校<small>教研工作台</small></span></a
      >
      <nav class="main-nav" aria-label="主导航">
        <a href="#/jobs" :class="{ current: route.startsWith('/jobs') }"
          >审核任务</a
        >
        <a href="#/templates" :class="{ current: route === '/templates' }"
          >审核模板</a
        >
      </nav>
      <a class="new-task-link" href="#/new">＋ 新建审核</a>
    </header>
    <main :class="jobId ? 'detail-main' : 'main-container'">
      <JobDetailView v-if="jobId" :key="jobId" :job-id="jobId" />
      <NewJobView v-else-if="route === '/new'" />
      <TemplatesView v-else-if="route === '/templates'" />
      <JobsView v-else />
    </main>
  </div>
</template>
