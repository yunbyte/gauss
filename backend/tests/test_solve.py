"""解题模块的纯逻辑测试：提示词加载、双通道消息组装与模型清单接口。"""

import pytest
from fastapi.testclient import TestClient

from app.agent.prompts import SOLVE_SYSTEM_PROMPT
from app.agent.solver import build_user_content
from app.main import app


def test_system_prompt_loads():
    """提示词文件加载成功，且包含输出结构约定。"""
    for section in ("思路", "步骤", "答案", "OCR"):
        assert section in SOLVE_SYSTEM_PROMPT


def test_text_only_content_is_plain_string():
    """纯文字题目的消息内容是字符串，并带题目引导语。"""
    content = build_user_content("解方程 x+1=2", None, None)
    assert isinstance(content, str)
    assert "解方程 x+1=2" in content


def test_dual_channel_content():
    """带图消息是 文本 + 图片 + 收尾指令 三段。"""
    data_url = "data:image/jpeg;base64,QUJD"
    content = build_user_content("只解第二问", "计算 $x^2$ 的值", data_url)
    assert isinstance(content, list)
    assert [part["type"] for part in content] == ["text", "image_url", "text"]
    # 第一段同时携带 OCR 文本与用户补充
    assert "$x^2$" in content[0]["text"]
    assert "只解第二问" in content[0]["text"]
    assert content[1]["image_url"]["url"] == data_url
    # 收尾指令放在最后，锚定任务
    assert content[2]["text"]


def test_empty_content_rejected():
    with pytest.raises(ValueError):
        build_user_content("", None, None)


def test_models_endpoint():
    client = TestClient(app)
    resp = client.get("/api/models")
    assert resp.status_code == 200
    body = resp.json()
    assert body["default"]
    assert all("alias" in m and "available" in m for m in body["models"])
