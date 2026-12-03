"""出站整形：表格降级成逐行文案（客户端不渲染表格的确定性兜底）。

覆盖真实故障形态（订单列表列粘连）、不该动的边界（代码块 / 普通含竖线句子）、
以及 ``decide_delivery`` 的接线。
"""

import pytest

from ai_service_agent.harness.outbound_format import flatten_markdown_tables
from ai_service_agent.harness.outbound_gate import TurnOrigin, decide_delivery

# 演示里真实出现的形态：四列订单表，Widget 丢掉 ``|`` 后列与列粘成一串。
ORDER_TABLE = """您名下共有 2 笔订单：

| 订单号 | 下单时间 | 金额 | 状态 |
| --- | --- | --- | --- |
| ORD-2026-10052 | 2026-09-12 | 10,530.1 THB | 已发货 |
| ORD-2026-10048 | 2026-09-05 | 26,195.4 THB | 已送达 |

需要看哪一笔的物流？"""

ORDER_TABLE_FLATTENED = """您名下共有 2 笔订单：

**订单号 ｜ 下单时间 ｜ 金额 ｜ 状态**
- **ORD-2026-10052** ｜ 2026-09-12 ｜ 10,530.1 THB ｜ 已发货
- **ORD-2026-10048** ｜ 2026-09-05 ｜ 26,195.4 THB ｜ 已送达

需要看哪一笔的物流？"""


def test_order_table_becomes_one_line_per_order():
    assert flatten_markdown_tables(ORDER_TABLE) == ORDER_TABLE_FLATTENED


def test_flattening_is_idempotent():
    once = flatten_markdown_tables(ORDER_TABLE)
    assert flatten_markdown_tables(once) == once


@pytest.mark.parametrize("text", ["普通回复，没有表格", "", None])
def test_text_without_table_is_returned_unchanged(text):
    assert flatten_markdown_tables(text) == text


def test_table_without_outer_pipes_is_flattened():
    text = "订单号 | 状态\n--- | ---\nORD-1 | 已发货"
    assert flatten_markdown_tables(text) == (
        "**订单号 ｜ 状态**\n- **ORD-1** ｜ 已发货"
    )


def test_alignment_row_with_colons_is_dropped():
    text = "| a | b |\n|:--|--:|\n| 1 | 2 |"
    assert flatten_markdown_tables(text) == "**a ｜ b**\n- **1** ｜ 2"


def test_escaped_pipe_stays_inside_the_cell():
    text = "| 字段 | 说明 |\n| --- | --- |\n| 尺寸 | 宽\\|高（cm） |"
    assert flatten_markdown_tables(text) == "**字段 ｜ 说明**\n- **尺寸** ｜ 宽|高（cm）"


def test_empty_cell_gets_a_placeholder_to_keep_columns_aligned():
    text = "| 项目 | 值 |\n| --- | --- |\n| 收件人 |  |"
    assert flatten_markdown_tables(text) == "**项目 ｜ 值**\n- **收件人** ｜ —"


def test_code_fence_is_left_alone():
    text = "```\n| a | b |\n| --- | --- |\n```"
    assert flatten_markdown_tables(text) == text


def test_horizontal_rule_after_a_line_with_pipe_is_not_a_table():
    """``A | B`` + ``---`` 是普通句子加分隔线，不是表格。"""
    text = "我们有 A | B 两种套餐\n---\n以上"
    assert flatten_markdown_tables(text) == text


def test_header_only_table_is_left_alone():
    text = "| 订单号 | 状态 |\n| --- | --- |"
    assert flatten_markdown_tables(text) == text


def test_decide_delivery_flattens_both_persist_and_outbound():
    """落库与出站同源：客户历史里不会再躺着一份表格。"""
    decision = decide_delivery(
        mode="ai", origin=TurnOrigin.AI_TURN, final=ORDER_TABLE
    )
    assert decision.persist == ORDER_TABLE_FLATTENED
    assert decision.outbound is True


def test_decide_delivery_keeps_short_followup_untouched():
    class _Spec:
        followup = "退款申请已提交"

    decision = decide_delivery(mode="ai", origin=TurnOrigin.SEAT_DECISION, success_spec=_Spec())
    assert decision.persist == "退款申请已提交"
