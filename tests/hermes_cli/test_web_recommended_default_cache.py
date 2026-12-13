"""Non-Nous ``GET /api/model/recommended-default`` cache + build budget.

The handler built the full models payload (provider discovery) on every
request with no cache and no timeout — 23.2s returning empty in the
Dec 12 2026 audit. The result is now cached per profile home + slug
(non-empty 300s, empty 30s so authenticate-then-ask onboarding is not
stuck with a pre-auth empty), and the build runs under a bounded budget
that degrades to the same graceful empty instead of waiting it out.
Timeout empties are not cached. Nous is untouched.
"""

import time

import pytest

pytest.importorskip("fastapi")


@pytest.fixture()
def models_mod(_isolate_hermes_home, monkeypatch):
    from hermes_cli.web_routers import models as mod

    mod._recommended_cache.clear()
    yield mod
    mod._recommended_cache.clear()


def test_second_call_served_from_cache(models_mod, monkeypatch):
    calls = []

    def fake_build(slug, profile):
        calls.append(slug)
        return {"provider": slug, "model": "some-model", "free_tier": None}

    monkeypatch.setattr(models_mod, "_build_recommended_default", fake_build)
    first = models_mod._recommended_default_cached("openrouter", None)
    second = models_mod._recommended_default_cached("openrouter", None)
    assert first == second == {
        "provider": "openrouter", "model": "some-model", "free_tier": None}
    assert calls == ["openrouter"]


def test_empty_result_cached_briefly_then_rebuilt(models_mod, monkeypatch):
    calls = []

    def fake_build(slug, profile):
        calls.append(slug)
        return {"provider": slug, "model": "", "free_tier": None}

    monkeypatch.setattr(models_mod, "_build_recommended_default", fake_build)
    models_mod._recommended_default_cached("nope", None)
    models_mod._recommended_default_cached("nope", None)
    assert calls == ["nope"]
    # Expire the entry: a post-auth ask must rebuild, not serve stale empty.
    for key, (_exp, value) in list(models_mod._recommended_cache.items()):
        models_mod._recommended_cache[key] = (time.monotonic() - 1, value)
    models_mod._recommended_default_cached("nope", None)
    assert calls == ["nope", "nope"]


def test_slow_build_times_out_to_empty_and_is_not_cached(models_mod, monkeypatch):
    calls = []

    def slow_build(slug, profile):
        calls.append(slug)
        time.sleep(0.5)
        return {"provider": slug, "model": "late-model", "free_tier": None}

    monkeypatch.setattr(models_mod, "_build_recommended_default", slow_build)
    monkeypatch.setattr(models_mod, "_RECOMMENDED_BUILD_BUDGET_S", 0.05)
    started = time.monotonic()
    result = models_mod._recommended_default_cached("slowpoke", None)
    assert result == {"provider": "slowpoke", "model": "", "free_tier": None}
    assert time.monotonic() - started < 0.4
    assert models_mod._recommended_cache == {}
    # Not cached: the next ask retries the build.
    models_mod._recommended_default_cached("slowpoke", None)
    assert calls == ["slowpoke", "slowpoke"]
