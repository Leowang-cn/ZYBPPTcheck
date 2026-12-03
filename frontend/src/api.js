import { ElMessage } from "element-plus";

export const categories = [
  "错别字",
  "标点",
  "标点与全半角",
  "标点配对",
  "语病",
  "知识性",
  "知识性错误",
  "公式与符号",
  "公式错误",
  "数字与单位",
  "图文一致性",
  "题答不一致",
  "选项完整性",
  "全半角与空格",
  "编号连续性",
  "页码与页数",
  "页面残留",
  "内容缺失",
  "格式",
  "其他",
];
export const stateLabels = {
  queued: "排队中",
  running: "审核中",
  done: "已完成",
  partial: "部分完成",
  failed: "失败",
};
export const confirmLabels = {
  pending: "待审核",
  confirmed: "已确认",
  ignored: "已忽略",
};
export const severityLabels = { high: "高", medium: "中", low: "低" };

// Only fixed, public messages reach the UI; never echo server exceptions or URLs.
export function safeError(data, status = 0) {
  const value = typeof data === "string" ? data : JSON.stringify(data || {});
  if (/cookie_invalid|Cookie 已失效/.test(value))
    return "Cookie 已失效，请重新提交";
  if (/render_unavailable|render_timeout|渲染服务/.test(value))
    return "渲染服务不可达或配置异常，请检查渲染服务配置后重试";
  if (status === 413) return "文件总大小超过限制，请减少文件后重试";
  if (status === 415) return "仅支持 pptx、html 和 zip 文件";
  if (status === 404) return "内容不存在或已删除，请刷新后重试";
  if (status === 409) return "当前操作存在冲突，请检查名称或任务状态后重试";
  if (status === 400 || status === 422)
    return "提交内容无效，请检查必填项、字段长度和课件链接";
  if (status === 401 || status === 403) return "服务访问失败，请检查服务配置";
  return "请求失败，请检查网络或稍后重试";
}

class PublicRequestError extends Error {}

export async function api(path, options = {}) {
  let response;
  try {
    const headers =
      options.body && !(options.body instanceof FormData)
        ? { "Content-Type": "application/json" }
        : {};
    response = await fetch(`/api${path}`, {
      ...options,
      headers: { ...headers, ...options.headers },
    });
  } catch {
    throw new PublicRequestError(safeError(null));
  }
  if (!response.ok) {
    let data = null;
    try {
      data = await response.json();
    } catch {
      /* public fallback below */
    }
    throw new PublicRequestError(safeError(data, response.status));
  }
  try {
    return await response.json();
  } catch {
    throw new PublicRequestError("服务响应异常，请稍后重试");
  }
}

export function reportError(error) {
  ElMessage.error(
    error instanceof PublicRequestError ? error.message : "操作失败，请重试",
  );
}

export async function download(path, filename) {
  let response;
  try {
    response = await fetch(`/api${path}`);
  } catch {
    throw new PublicRequestError(safeError(null));
  }
  if (!response.ok) {
    let data = null;
    try {
      data = await response.json();
    } catch {
      /* do not display raw text */
    }
    throw new PublicRequestError(safeError(data, response.status));
  }
  let blob;
  try {
    blob = await response.blob();
  } catch {
    throw new PublicRequestError("下载失败，请检查网络后重试");
  }
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

export function navigate(path) {
  location.hash = path;
}
export function formatTime(value) {
  if (!value) return "—";
  // SQLite returns UTC without a suffix for older rows.
  return new Date(
    /[Z+]|-\d\d:\d\d$/.test(value) ? value : `${value}Z`,
  ).toLocaleString("zh-CN", { hour12: false });
}
export function progressPercent(job) {
  if (job.status === "done") return 100;
  const progress = job.progress || {};
  if (typeof progress === "number") return Math.min(100, Math.round(progress));
  return progress.total
    ? Math.round(((progress.completed || 0) / progress.total) * 100)
    : 0;
}
