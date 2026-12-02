import re

import pytest
import yaml
from fastapi.testclient import TestClient

from factory import i18n, site_app

LANGS = ["ru", "kk", "uz"]


def flat(d, prefix=""):
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flat(v, key + "."))
        else:
            out[key] = v
    return out


def raw(lang):
    return flat(yaml.safe_load((i18n.I18N_DIR / f"{lang}.yaml").read_text(encoding="utf-8-sig")))


@pytest.mark.parametrize("lang", LANGS)
def test_every_string_is_translated(lang):
    en, other = raw("en"), raw(lang)
    missing = sorted(set(en) - set(other))
    assert not missing, f"{lang} is missing: {missing[:10]}"
    extra = sorted(set(other) - set(en))
    assert not extra, f"{lang} has unknown keys: {extra[:10]}"


@pytest.mark.parametrize("lang", LANGS)
def test_placeholders_match_english(lang):
    en, other = raw("en"), raw(lang)
    for key, value in en.items():
        if isinstance(value, str):
            assert set(re.findall(r"\{(\w+)\}", value)) == set(re.findall(r"\{(\w+)\}", str(other[key]))), key


@pytest.mark.parametrize("lang", LANGS)
def test_list_lengths_match(lang):
    en, other = raw("en"), raw(lang)
    for key, value in en.items():
        if isinstance(value, list):
            assert len(other[key]) == len(value), key


def test_no_key_shadows_a_dict_method():
    """Templates use dot access (L.ui.copy); a key named like a dict method would show '<built-in method ...>'."""
    reserved = set(dir(dict))
    bad = [k for k in raw("en") if any(part in reserved for part in k.split("."))]
    assert not bad, bad


def test_pick_language():
    assert i18n.pick_language("ru", "kk", "uz") == "ru"            # explicit choice wins
    assert i18n.pick_language(None, "kk", "ru-RU,ru") == "kk"       # then the remembered cookie
    assert i18n.pick_language(None, None, "uz-UZ,uz;q=0.9") == "uz"  # then the browser
    assert i18n.pick_language("xx", None, "de-DE") == "en"          # unknown -> English


@pytest.fixture
def client(tmp_path):
    return TestClient(site_app.create_site(db_path=tmp_path / "t.db", files_root=tmp_path, run_in_thread=False,
                                           secret=b"k" * 32))


@pytest.mark.parametrize("lang,phrase,english_left", [
    ("ru", "Интеллект, который", "How it works"),
    ("kk", "Сіз үшін жұмыс", "How it works"),
    ("uz", "Siz uchun ishlaydigan", "How it works"),
    ("en", "Intelligence that", "Как это работает"),
])
def test_home_in_each_language(client, lang, phrase, english_left):
    page = client.get(f"/?lang={lang}")
    assert page.status_code == 200
    assert phrase in page.text and f'<html lang="{lang}">' in page.text
    assert english_left not in page.text


def test_language_choice_is_remembered(client):
    client.get("/?lang=kk")
    assert client.cookies.get("lang") == "kk"
    assert "Аккаунт ашу" in client.get("/signup").text        # no ?lang needed any more


def test_browser_language_used_by_default(client):
    page = client.get("/", headers={"accept-language": "ru-RU,ru;q=0.9,en;q=0.8"})
    assert "Простые ежемесячные тарифы" in page.text


def test_broken_reasons_are_dropped():
    from factory import agent_library
    assert agent_library.good_reason("Answers customer questions on Instagram in Russian and Uzbek.")
    assert not agent_library.good_reason("Сақтауынан ықпарынан ықпарынан ықпарынан ықпарынан ықпарынан")  # repetition
    assert not agent_library.good_reason("ok")
    assert not agent_library.good_reason("x " * 200)


def test_kazakh_uses_translated_questions(client, monkeypatch):
    from factory import intake
    def should_not_run(*a, **k):
        raise AssertionError("model questions must not be used for kk")
    monkeypatch.setattr(intake, "clarifying_questions", should_not_run)
    client.get("/?lang=kk")
    client.post("/signup", data={"name": "A", "email": "kk@example.com", "password": "longpassword", "plan": "trial"})
    page = client.post("/app/new", data={"name": "Kafe", "description": "Kofehana", "request": "Instagram"})
    assert "Клиенттеріңіз кімдер және қай қалада не елде?" in page.text


def test_errors_are_translated(client):
    client.get("/?lang=kk")
    r = client.post("/signup", data={"name": "A", "email": "a@example.com", "password": "short", "plan": "trial"})
    assert "Құпиясөз кемінде 8 таңба болуы керек." in r.text
    client.get("/?lang=uz")
    bad = client.post("/login", data={"email": "nobody@example.com", "password": "x"})
    assert "Email yoki parol noto‘g‘ri." in bad.text
