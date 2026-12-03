"""Canonical public categories for model and deterministic findings."""

from __future__ import annotations

CATEGORY_ENUM = (
    "错别字",
    "标点与格式",
    "语病",
    "知识性错误",
    "公式与符号",
    "数字与单位",
    "图文一致性",
    "题答一致性",
    "编号",
    "页码与页数",
    "页面残留",
    "内容缺失",
    "选项完整性",
    "其他",
)

_ALIASES = {
    "标点": "标点与格式",
    "标点符号": "标点与格式",
    "标点配对": "标点与格式",
    "标点与全半角": "标点与格式",
    "全半角与空格": "标点与格式",
    "格式": "标点与格式",
    "知识性": "知识性错误",
    "公式错误": "公式与符号",
    "题答不一致": "题答一致性",
    "编号连续性": "编号",
}


def normalize_category(value: object) -> str:
    category = str(value or "").strip()
    if category in CATEGORY_ENUM:
        return category
    return _ALIASES.get(category, "其他")
