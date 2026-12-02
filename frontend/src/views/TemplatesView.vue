<script setup>
import { onMounted, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { api, reportError } from "../api";
const templates = ref([]),
  loading = ref(false),
  dialog = ref(false),
  saving = ref(false),
  error = ref("");
const form = ref({ name: "", content: "" }),
  editingId = ref(null);
async function load() {
  loading.value = true;
  try {
    templates.value = (await api("/prompt-templates")).items;
    error.value = "";
  } catch (e) {
    error.value = e.message;
  } finally {
    loading.value = false;
  }
}
onMounted(load);
function edit(template) {
  editingId.value = template?.id || null;
  form.value = { name: template?.name || "", content: template?.content || "" };
  dialog.value = true;
}
async function save() {
  if (!form.value.name.trim() || !form.value.content.trim())
    return ElMessage.warning("请填写模板名称和审核要求");
  saving.value = true;
  try {
    await api(
      editingId.value
        ? `/prompt-templates/${editingId.value}`
        : "/prompt-templates",
      {
        method: editingId.value ? "PUT" : "POST",
        body: JSON.stringify(form.value),
      },
    );
    dialog.value = false;
    ElMessage.success("模板已保存");
    await load();
  } catch (e) {
    reportError(e);
  } finally {
    saving.value = false;
  }
}
async function remove(template) {
  try {
    await ElMessageBox.confirm(`删除模板「${template.name}」？`, "删除模板", {
      type: "warning",
      confirmButtonText: "删除",
      cancelButtonText: "取消",
    });
  } catch {
    return;
  }
  try {
    await api(`/prompt-templates/${template.id}`, { method: "DELETE" });
    ElMessage.success("模板已删除");
    await load();
  } catch (e) {
    reportError(e);
  }
}
</script>

<template>
  <div class="page-heading">
    <div>
      <p class="eyebrow">REVIEW GUIDELINES</p>
      <h1>审核模板</h1>
      <p class="muted">把常用审核要求保存下来，让每次检查更有针对性。</p>
    </div>
    <el-button type="primary" size="large" @click="edit()"
      >＋ 新建模板</el-button
    >
  </div>
  <el-alert
    v-if="error"
    :title="error"
    type="error"
    :closable="false"
    show-icon
  />
  <div class="template-grid" v-loading="loading">
    <section
      v-for="template in templates"
      :key="template.id"
      class="surface template-card"
    >
      <div class="template-top">
        <span class="template-symbol">≡</span
        ><el-tag
          v-if="template.is_builtin"
          type="info"
          effect="plain"
          size="small"
          >内置模板</el-tag
        ><el-tag v-else type="success" effect="plain" size="small"
          >自定义</el-tag
        >
      </div>
      <h2>{{ template.name }}</h2>
      <p class="template-content">{{ template.content }}</p>
      <div class="template-actions">
        <el-button text type="primary" @click="edit(template)"
          >编辑模板</el-button
        ><el-button
          v-if="!template.is_builtin"
          text
          type="danger"
          @click="remove(template)"
          >删除</el-button
        ><span v-else class="tiny muted">内置模板不可删除</span>
      </div>
    </section>
  </div>
  <el-dialog
    v-model="dialog"
    :title="editingId ? '编辑审核模板' : '新建审核模板'"
    width="560px"
    :close-on-click-modal="false"
    ><el-form label-position="top"
      ><el-form-item label="模板名称"
        ><el-input v-model="form.name" maxlength="120" /></el-form-item
      ><el-form-item label="审核要求"
        ><el-input
          v-model="form.content"
          type="textarea"
          :rows="8" /></el-form-item></el-form
    ><template #footer
      ><el-button @click="dialog = false">取消</el-button
      ><el-button type="primary" :loading="saving" @click="save"
        >保存模板</el-button
      ></template
    ></el-dialog
  >
</template>
