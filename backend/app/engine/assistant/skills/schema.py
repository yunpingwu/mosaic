"""仓库内置技能的静态元数据。工具权限由注册表单独校验。"""

from pydantic import BaseModel, ConfigDict, Field, field_validator


class SkillSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    description: str = Field(min_length=1)
    tools: tuple[str, ...] = ()

    @field_validator("tools")
    @classmethod
    def unique_tools(cls, tools: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(tools)) != len(tools):
            raise ValueError("技能工具声明重复")
        return tools
