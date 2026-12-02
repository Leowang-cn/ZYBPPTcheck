<script setup>
import { computed, onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { api, navigate, reportError } from "../api";
const title = ref(""),
  files = ref([]),
  urls = ref(""),
  cookie = ref(""),
  dragging = ref(false);
const templates = ref([]),
  selectedTemplate = ref(""),
  prompt = ref(""),
  saveTemplate = ref(false),
  templateName = ref("");
const models = ref([]),
  ocrModel = ref(""),
  reviewModel = ref(""),
  maxUploadMb = ref(200);
const loading = ref(false),
  submitting = ref(false),
  configReady = ref(false),
  configError = ref(""),
  fileInput = ref(null);
const totalSize = computed(() =>
  files.value.reduce((sum, f) => sum + f.size, 0),
);
const fileError = computed(() =>
  totalSize.value > maxUploadMb.value * 1024 ** 2
    ? `文件总大小超过 ${maxUploadMb.value} MB，请移除部分文件`
    : "",
);
const ocrModels = computed(() =>
  models.value.filter((m) => ["ocr", "both"].includes(m.role) && m.vision),
);
const reviewModels = computed(() =>
  models.value.filter((m) => ["review", "both"].includes(m.role)),
);
function formatSize(bytes) {
  return bytes >= 1024 ** 2
    ? `${(bytes / 1024 ** 2).toFixed(1)} MB`
    : `${(bytes / 1024).toFixed(1)} KB`;
}
function addFiles(list) {
  const valid = [...list].filter((f) => /\.(pptx|html?|zip)$/i.test(f.name));
  if (valid.length !== list.length)
    ElMessage.warning("仅支持 pptx、html 和 zip 文件");
  for (const file of valid)
    if (
      !files.value.some(
        (f) =>
          f.name === file.name &&
          f.size === file.size &&
          f.lastModified === file.lastModified,
      )
    )
      files.value.push(file);
  if (fileInput.value) fileInput.value.value = "";
}
function drop(event) {
  dragging.value = false;
  addFiles(event.dataTransfer.files);
}
function selectTemplate(id) {
  prompt.value = templates.value.find((t) => t.id === id)?.content || "";
}
async function load() {
  loading.value = true;
  try {
    const [modelConfig, templateData] = await Promise.all([
      api("/config/models"),
      api("/prompt-templates"),
    ]);
    models.value = modelConfig.models;
    maxUploadMb.value = modelConfig.max_upload_mb || 200;
    ocrModel.value =
      modelConfig.default_ocr_model || ocrModels.value[0]?.name || "";
    reviewModel.value =
      modelConfig.default_review_model || reviewModels.value[0]?.name || "";
    templates.value = templateData.items;
    selectedTemplate.value = templates.value[0]?.id || "";
    selectTemplate(selectedTemplate.value);
    configReady.value = true;
    configError.value = "";
  } catch (e) {
    configError.value = e.message;
  } finally {
    loading.value = false;
  }
}
onMounted(load);
async function submit() {
  if (submitting.value) return;
  const cookieValue = cookie.value.trim().replace(/^cookie\s*:\s*/i, "");
  const links = urls.value
    .split(/\r?\n/)
    .map((u) => u.trim())
    .filter(Boolean);
  if (!files.value.length && !links.length)
    return ElMessage.warning("请添加至少一个文件或课件链接");
  if (fileError.value) return ElMessage.warning(fileError.value);
  if (!prompt.value.trim()) return ElMessage.warning("请填写审核要求");
  if (
    links.some((u) => {
      try {
        return !["https:", "http:"].includes(new URL(u).protocol);
      } catch {
        return true;
      }
    })
  )
    return ElMessage.warning(
      "请检查课件链接，每行填写一个完整的 http 或 https URL",
    );
  if (links.length && !cookieValue)
    return ElMessage.warning("课件链接需要填写共用 Cookie");
  if (saveTemplate.value && !templateName.value.trim())
    return ElMessage.warning("请填写新模板名称");
  submitting.value = true;
  try {
    let templateId = selectedTemplate.value;
    if (saveTemplate.value) {
      const template = await api("/prompt-templates", {
        method: "POST",
        body: JSON.stringify({
          name: templateName.value.trim(),
          content: prompt.value,
        }),
      });
      templateId = template.id;
      templates.value.push(template);
      selectedTemplate.value = template.id;
      saveTemplate.value = false;
    }
    const body = new FormData();
    files.value.forEach((file) => body.append("files[]", file));
    body.append("urls", JSON.stringify(links.map((url) => ({ url }))));
    body.append("shared_cookie", cookieValue);
    body.append("title", title.value.trim() || "课件审核");
    body.append("prompt_text", prompt.value);
    if (templateId) body.append("prompt_template_id", templateId);
    body.append("ocr_model", ocrModel.value);
    body.append("review_model", reviewModel.value);
    const result = await api("/jobs", { method: "POST", body });
    cookie.value = "";
    navigate(`/jobs/${result.job_id}`);
  } catch (e) {
    reportError(e);
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <div class="page-heading">
    <div>
      <p class="eyebrow">NEW REVIEW</p>
      <h1>新建审核</h1>
      <p class="muted">添加课件，选择审核要求，开始逐页检查。</p>
    </div>
    <el-button text @click="navigate('/jobs')">返回任务列表 ↗</el-button>
  </div>
  <el-alert
    v-if="configError"
    :title="configError"
    type="error"
    :closable="false"
    show-icon
    class="spaced-alert"
    ><template #default
      ><el-button text @click="load">重新加载配置</el-button></template
    ></el-alert
  >
  <el-form
    label-position="top"
    class="new-job-layout"
    @submit.prevent="submit"
    v-loading="loading"
  >
    <div class="new-main-column">
      <section class="surface form-section">
        <div class="section-title">
          <span class="step-number">01</span>
          <div>
            <h2>添加课件</h2>
            <p class="muted">支持文件与课件链接混合提交</p>
          </div>
        </div>
        <el-form-item label="任务名称"
          ><el-input
            v-model="title"
            placeholder="例如：七年级数学 · 不等式单元"
            maxlength="255"
            show-word-limit
        /></el-form-item>
        <div
          class="upload-zone"
          :class="{ dragging }"
          @dragover.prevent="dragging = true"
          @dragleave.prevent="dragging = false"
          @drop.prevent="drop"
          @click="fileInput.click()"
          @keydown.enter.prevent="fileInput.click()"
          @keydown.space.prevent="fileInput.click()"
          role="button"
          tabindex="0"
          aria-label="选择或拖拽上传课件文件"
        >
          <span class="upload-icon">↥</span
          ><strong>拖拽课件到这里，或 <em>选择文件</em></strong
          ><span>支持 PPTX、HTML、ZIP · 总大小不超过 {{ maxUploadMb }} MB</span>
          <input
            ref="fileInput"
            class="visually-hidden"
            type="file"
            multiple
            accept=".pptx,.html,.htm,.zip"
            @change="addFiles($event.target.files)"
          />
        </div>
        <div v-if="files.length" class="file-list">
          <div
            v-for="(file, index) in files"
            :key="`${file.name}-${file.lastModified}`"
            class="file-row"
          >
            <span class="file-type">{{
              file.name.split(".").pop().toUpperCase()
            }}</span
            ><span class="file-name">{{ file.name }}</span
            ><span class="muted">{{ formatSize(file.size) }}</span
            ><el-button
              text
              type="danger"
              :aria-label="`移除 ${file.name}`"
              @click="files.splice(index, 1)"
              >×</el-button
            >
          </div>
          <div class="file-total">
            共 {{ files.length }} 个文件 · {{ formatSize(totalSize) }}
          </div>
        </div>
        <el-alert
          v-if="fileError"
          :title="fileError"
          type="error"
          :closable="false"
          show-icon
        />
        <el-divider content-position="center">或添加课件链接</el-divider>
        <el-form-item label="课件链接"
          ><el-input
            v-model="urls"
            type="textarea"
            :rows="3"
            placeholder="每行一个完整的课件 URL"
        /></el-form-item>
        <el-form-item label="共用 Cookie"
          ><el-input
            v-model="cookie"
            type="password"
            show-password
            autocomplete="off"
            placeholder="仅用于本次任务，所有链接共用"
        /></el-form-item>
        <el-collapse class="quiet-collapse"
          ><el-collapse-item title="如何复制 Cookie" name="cookie"
            ><p>
              打开课件 → F12 → Network → 刷新 → 点任意课件系统请求 → Request
              Headers → 复制 Cookie 请求头整行。
            </p>
            <p class="muted">
              Cookie 只用于本次课件访问，不会保存在浏览器本地存储中。
            </p></el-collapse-item
          ></el-collapse
        >
      </section>
      <section class="surface form-section">
        <div class="section-title">
          <span class="step-number">02</span>
          <div>
            <h2>审核要求</h2>
            <p class="muted">选择模板后，可继续补充学科与审核重点</p>
          </div>
        </div>
        <el-form-item label="审核模板"
          ><el-select
            v-model="selectedTemplate"
            placeholder="选择审核模板"
            clearable
            @change="selectTemplate"
            ><el-option
              v-for="template in templates"
              :key="template.id"
              :value="template.id"
              :label="template.name" /></el-select
        ></el-form-item>
        <el-form-item label="具体审核要求"
          ><el-input
            v-model="prompt"
            type="textarea"
            :rows="6"
            placeholder="描述需要检查的内容与范围"
        /></el-form-item>
        <el-checkbox v-model="saveTemplate">保存为新模板</el-checkbox>
        <el-form-item
          v-if="saveTemplate"
          label="新模板名称"
          class="template-name-field"
          ><el-input
            v-model="templateName"
            maxlength="120"
            placeholder="给这份审核要求起一个名字"
        /></el-form-item>
      </section>
      <section class="surface advanced-section">
        <el-collapse
          ><el-collapse-item title="高级设置 · 模型选择" name="advanced"
            ><div class="form-two-columns">
              <el-form-item label="OCR 模型"
                ><el-select v-model="ocrModel"
                  ><el-option
                    v-for="model in ocrModels"
                    :key="model.name"
                    :value="model.name"
                    :label="model.name" /></el-select></el-form-item
              ><el-form-item label="审核模型"
                ><el-select v-model="reviewModel"
                  ><el-option
                    v-for="model in reviewModels"
                    :key="model.name"
                    :value="model.name"
                    :label="model.name" /></el-select
              ></el-form-item></div></el-collapse-item
        ></el-collapse>
      </section>
    </div>
    <aside class="surface submit-panel">
      <p class="eyebrow">READY TO REVIEW</p>
      <h2>准备就绪后<br />开始审核</h2>
      <p class="muted">
        系统将逐页识别并检查课件。完成后，你可以修改、补充并确认审核意见。
      </p>
      <div class="submit-summary">
        <span>已添加文件</span><b>{{ files.length }} 个</b><span>课件链接</span
        ><b>{{ urls.split(/\r?\n/).filter((u) => u.trim()).length }} 个</b>
      </div>
      <el-button
        type="primary"
        size="large"
        :loading="submitting"
        :disabled="!configReady || !!fileError"
        native-type="submit"
        >提交审核 →</el-button
      >
      <p class="tiny muted">提交后可在任务详情查看实时进度</p>
    </aside>
  </el-form>
</template>
