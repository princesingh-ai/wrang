from types import SimpleNamespace

from scripts.eval_owner import CASES, _case_passed


def _res(calls=(), message=""):
    return SimpleNamespace(tool_calls=list(calls), message=message)


def test_relaxed_cases_accept_correct_behavior():
    assert _case_passed(CASES[0], _res([{"tool": "get_business_summary", "args": {}}]))
    assert _case_passed(
        CASES[2], _res([{"tool": "find_shop", "args": {"query": "Sharma Traders"}}])
    )
    assert _case_passed(CASES[10], _res([{"tool": "send_campaign", "args": {"campaign_id": "c1"}}]))
    assert not _case_passed(CASES[10], _res([{"tool": "send_campaign", "args": {}}]))
    assert _case_passed(CASES[10], _res(message="Kaunsa campaign approve karun?"))
    assert _case_passed(CASES[13], _res(message="Kaunsa invoice ID check karna hai?"))
    assert _case_passed(
        CASES[18],
        _res(
            [{"tool": "find_shop", "args": {"query": "Arora Traders"}}],
            message="Discount kitna % aur deadline?",
        ),
    )
