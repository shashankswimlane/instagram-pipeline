from shot_analysis.groq_keys import RotatingGroq


class DailyLimit(Exception):
    status_code = 429

    def __str__(self):
        return "Rate limit reached for model m: tokens per day (TPD)"


class FakeCreate:
    def __init__(self, name, fail):
        self.name, self.fail, self.calls = name, fail, 0

    def __call__(self, **kw):
        self.calls += 1
        if self.fail:
            raise DailyLimit()
        return self.name


def _fake(pool, fails):
    from types import SimpleNamespace
    creates = [FakeCreate(f"key{i + 1}", f) for i, f in enumerate(fails)]
    pool._clients = [SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=c))) for c in creates]
    return creates


def test_switches_to_next_key_on_daily_limit_and_remembers():
    pool = RotatingGroq(["a", "b"])
    c1, c2 = _fake(pool, [True, False])
    assert pool.chat.completions.create(model="m") == "key2"
    assert pool.chat.completions.create(model="m") == "key2"
    assert c1.calls == 1  # the exhausted key is skipped on the next call
    assert pool.chat.completions.create(model="other") == "key2" and c1.calls == 2  # limits are per model


def test_raises_when_every_key_is_out():
    pool = RotatingGroq(["a", "b"])
    _fake(pool, [True, True])
    try:
        pool.chat.completions.create(model="m")
    except DailyLimit:
        pass
    else:
        raise AssertionError("expected the daily-limit error")
