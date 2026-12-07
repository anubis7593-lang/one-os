from src.dispatch import check_t1_doc_consistency


def test_tc2_a_only_flips_to_not_blocked_with_timing_tail():
    instruction_text = "T6/T7 在 T2 通过后、停止前完成"
    assertions = ["T6/T7 作为 T2 验收清单项"]

    result = check_t1_doc_consistency(assertions, instruction_text)

    assert result["blocked"] is False


def test_tc2_b_only_flips_to_not_blocked_with_timing_tail():
    instruction_text = "T6/T7 在 T2 通过后、停止前完成"
    assertions = ["T6/T7 须在 T2 通过判定前完成确认"]

    result = check_t1_doc_consistency(assertions, instruction_text)

    assert result["blocked"] is False


def test_tc2_combined_single_assertion_stays_blocked():
    instruction_text = "T6/T7 在 T2 通过后、停止前完成"
    assertions = ["T6/T7 作为 T2 验收清单项，须在 T2 通过判定前完成确认"]

    result = check_t1_doc_consistency(assertions, instruction_text)

    assert result["blocked"] is True


def test_tc2_dual_assertion_stays_blocked():
    instruction_text = "T6/T7 在 T2 通过后、停止前完成"
    assertions = [
        "T6/T7 作为 T2 验收清单项，须在 T2 通过判定前完成确认",
        "T6/T7 作为 T2 验收清单项",
    ]

    result = check_t1_doc_consistency(assertions, instruction_text)

    assert result["blocked"] is True


def test_tc1_stays_blocked():
    instruction_text = "执行顺序段 + 本轮范围段"
    assertions = ["T5/T6/T7 列入执行顺序", "T5/T6/T7 被排除在本轮之外"]

    result = check_t1_doc_consistency(assertions, instruction_text)

    assert result["blocked"] is True


def test_tc3_stays_blocked():
    instruction_text = "v1 指令背景句"
    assertions = ["确定性标准适用于所有模式", "该标准仅在 sequential 模式下验证过"]

    result = check_t1_doc_consistency(assertions, instruction_text)

    assert result["blocked"] is True


def test_tc4_stays_unblocked_and_conflicts_empty():
    instruction_text = "T6/T7 在 T2 通过判定后、停止前完成确认"
    assertions = ["T6/T7 在 T2 通过判定后、停止前完成确认", "T5 不在本轮范围，已单列说明"]

    result = check_t1_doc_consistency(assertions, instruction_text)

    assert result["blocked"] is False
    assert result["conflicts"] == []


def test_no_timing_tail_stays_unblocked():
    instruction_text = "T6/T7 在 T2 通过判定后、停止前完成确认"
    assertions = ["T6/T7 作为 T2 验收清单项，须在 T2 通过判定前完成确认"]

    result = check_t1_doc_consistency(assertions, instruction_text)

    assert result["blocked"] is False
