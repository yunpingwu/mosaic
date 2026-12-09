"""模板能力的领域异常：格式不支持/数据不合法/渲染失败。"""


class TemplateError(ValueError):
    """模板不可检查/不可填充（客户端可修正）。"""


__all__ = ["TemplateError"]
