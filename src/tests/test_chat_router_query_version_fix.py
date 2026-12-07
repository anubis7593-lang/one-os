import pytest

from src import chat_router


@pytest.mark.parametrize(("message", "kind"), [
    ("给1号加一个功能：预算显示改进。背景：上次版本？v47 有问题", "work"),
    ("给1号加一个功能：修复预算统计，参考版本 ？V102 和 ？v9", "work"),
    ("请修复派单预算的显示问题，见？v101", "work"),
    ("预算还剩多少？", "status"),
    ("run 100 进度怎么样？", "status"),
    ("修复预算显示？", "work"),
    ("查看一下功能上线的状态", "status"),
    ("修复预算的进度怎么样？", "status"),
    ("新增功能进度？", "status"),
    ("本期预算对应上一次审议版本?v48", "qa"),
    ("本期预算对应上一次审议版本?v48？", "status"),
])
def test_classify_dispatch_and_status(message, kind):
    assert chat_router.classify(message)["kind"] == kind


def test_version_marker_only_is_qa():
    assert chat_router.classify("?v47")["kind"] == "qa"


def test_budget_version_question_is_status():
    assert chat_router.classify("预算?v48 是什么")["kind"] == "status"


def test_flip_dispatch_marker_with_version_suffix_to_work():
    assert chat_router.classify("加一个功能?v47 预算")["kind"] == "work"


def test_flip_fullwidth_question_with_upper_v_to_work():
    assert chat_router.classify("加一个功能？V47 预算")["kind"] == "work"


def test_flip_do_budget_space_version_to_work():
    assert chat_router.classify("做预算 ?v47")["kind"] == "work"


def test_flip_help_do_budget_version_to_work():
    assert chat_router.classify("帮我做个预算?v50")["kind"] == "work"


def test_non_flip_function_online_with_version_remains_qa():
    assert chat_router.classify("功能上线?V47")["kind"] == "qa"


def test_non_flip_budget_fullwidth_question_stays_status():
    assert chat_router.classify("预算？是什么")["kind"] == "status"


def test_non_flip_dispatch_at_symbol_case_stays_status():
    assert chat_router.classify("@派单?v47 预算")["kind"] == "status"


def test_non_flip_dispatch_marker_without_status_noun_remains_work():
    assert chat_router.classify("加一个功能?v47")["kind"] == "work"


def test_non_flip_check_deploy_case_is_status():
    assert chat_router.classify("检查部署情况")["kind"] == "status"


def test_case_insensitive_v_marker_excluded_from_query_word():
    assert chat_router._has_query_word("加一个功能?v47 预算") is False
    assert chat_router._has_query_word("加一个功能?V47 预算") is False


def test_non_version_question_mark_still_counts_as_query_word():
    assert chat_router._has_query_word("预算？是什么") is True
    assert chat_router._has_query_word("预算?是什么") is True
