"""问答助手域 ORM：暂无业务表。

会话状态由 LangGraph checkpoint 管理；长期记忆由 ``AsyncPostgresStore`` 管理
（``memory_store`` schema），都不属于 Web 业务表。域包保留给后续助手侧配置/收藏。
"""
