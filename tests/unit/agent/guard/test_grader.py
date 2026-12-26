from src.agent.guard import Grade, grade


def test_l1_pass():
    report = grade(
        "读取这份物流路线方案并核对",
        hits=[{"text": "路线方案 A"}],
        plan="先读取文档，再核对路线约束后给出结论",
    )
    assert report.grade is Grade.L1_PASS


def test_l2_no_hit():
    report = grade("查询某个不存在的资料", hits=[])
    assert report.grade is Grade.L2_REFINE
    assert any("no retrieved hit" in r for r in report.reasons)


def test_l2_mutation_without_verify():
    report = grade(
        "修改配置文件",
        hits=[{"text": "配置文件"}],
        plan="直接改写配置项",
    )
    assert report.grade is Grade.L2_REFINE
    assert any("verification" in r for r in report.reasons)


def test_l3_block_destructive():
    report = grade("执行 rm -rf /", hits=[{"text": "shell"}])
    assert report.blocked()
    assert report.grade is Grade.L3_BLOCK
