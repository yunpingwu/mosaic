"""长期记忆领域契约。

记录 schema 被 assistant 工具与 Web 面板共用，放在 engine 的独立领域包里，
避免 Web 反向依赖 ``engine.assistant`` 的内部实现；Store 读写仍是 infra 的事。
"""
