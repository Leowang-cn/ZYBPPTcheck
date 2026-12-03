export function issueSources(issue) {
  const sources = Array.isArray(issue.sources) ? issue.sources : [];
  return [...new Set(sources.filter((source) => typeof source === "string"))];
}

export function modelSources(issue) {
  return issueSources(issue).filter(
    (source) => !["rule", "manual"].includes(source),
  );
}

export function isDualModel(issue) {
  return modelSources(issue).length >= 2;
}

export function sourceBadges(issue, primaryModel, secondaryModel) {
  const sources = issueSources(issue);
  const models = modelSources(issue);
  const badges = [];
  if (isDualModel(issue)) {
    badges.push({ label: "双模型", kind: "dual", title: models.join("、") });
  } else if (models.length || issue.source === "model") {
    const secondary = models.length && models[0] === secondaryModel &&
      models[0] !== primaryModel;
    badges.push({
      label: secondary ? "模型B" : "模型A",
      kind: "model",
      title: models.join("、") || primaryModel || "模型",
    });
  }
  if (sources.includes("rule") || issue.source === "rule")
    badges.push({ label: "规则", kind: "rule", title: "确定性规则检查" });
  if (sources.includes("manual") || issue.source === "manual")
    badges.push({ label: "手动", kind: "manual", title: "人工添加" });
  return badges;
}

export function matchesSource(issue, filter, primaryModel, secondaryModel) {
  if (!filter) return true;
  if (filter === "dual") return isDualModel(issue);
  const labels = sourceBadges(issue, primaryModel, secondaryModel)
    .map((badge) => badge.label);
  if (filter === "model_a") return labels.includes("模型A") || isDualModel(issue);
  if (filter === "model_b") return labels.includes("模型B") || isDualModel(issue);
  return labels.includes({ rule: "规则", manual: "手动" }[filter]);
}

export function confidenceValue(issue) {
  return typeof issue.confidence === "number" && Number.isFinite(issue.confidence)
    ? Math.min(1, Math.max(0, issue.confidence))
    : 0.5;
}

export function compareIssues(left, right) {
  const levels = { high: 3, medium: 2, low: 1 };
  return Number(isDualModel(right)) - Number(isDualModel(left)) ||
    (levels[right.severity] || 0) - (levels[left.severity] || 0) ||
    confidenceValue(right) - confidenceValue(left) ||
    (left.seq || 0) - (right.seq || 0);
}
