from src.agent.route import classify, triage


def test_classify_code():
    assert classify("帮我写一个 Python 函数修复这个报错") == "code"


def test_classify_config():
    assert classify("给我一套预算配置方案和风险参数") == "config"


def test_classify_query():
    assert classify("这个流程是什么，怎么查询") == "query"


def test_classify_other():
    assert classify("今天天气") == "other"


def test_triage_thresholds():
    assert triage(10) == "direct"
    assert triage(15) == "direct"
    assert triage(16) == "hybrid"
    assert triage(50) == "hybrid"
    assert triage(51) == "summarize"
