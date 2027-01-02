"""用预定模型输出驱动真实助手图，文件仅写到每例独立目录。"""

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel

from app.engine.assistant import graph
from app.engine.assistant.middleware import compaction
from app.engine.assistant.workspace import paths


class RecordingModel(GenericFakeChatModel):
    seen: list[list[str]] = []
    history: list[list] = []

    def bind_tools(self, tools, **kwargs):
        self.seen.append([tool.name for tool in tools])
        return self

    def _generate(self, messages, *args, **kwargs):
        self.history.append(messages)
        return super()._generate(messages, *args, **kwargs)


@pytest.fixture
def scripted(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "MATERIAL_ROOT", tmp_path)

    def setup(*replies):
        model = RecordingModel(messages=iter(replies), disable_streaming=True)
        for module in (graph, compaction):
            monkeypatch.setattr(module, "get_llm_client", lambda **kw: model)
        return model

    return setup
