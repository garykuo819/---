from app import normalize as n
from app.sources import postal
from tests.conftest import write_postal


def test_ubn_checksum_and_leading_zero():
    assert n.valid_ubn("22099131")          # well-known valid number
    assert not n.valid_ubn("22099132")
    assert n.normalize_ubn("3063703") == "03063703"     # spreadsheet lost the leading zero
    assert n.normalize_ubn("03063703.0") == "03063703"
    assert n.normalize_ubn("12345678") is None or n.valid_ubn("12345678")


def test_phone_rules():
    assert n.normalize_phone("(02) 2698-1222") == "0226981222"
    assert n.normalize_phone("+886-2-2698-1222") == "0226981222"
    assert n.normalize_phone("02-2698-1222 #123") == "0226981222"
    assert n.normalize_phone("0912-345-678") == "0912345678"
    assert n.normalize_phone("2698-1222") is None        # no area code -> not guessed
    assert n.normalize_phone("123") is None


def test_email_rules_and_placeholders():
    assert n.normalize_email("mailto:Sales@Foo.com.tw") == "sales@foo.com.tw"
    assert n.normalize_email("logo@2x.png") is None
    assert n.normalize_email("someone@example.com") is None
    n.configure_placeholders(["internal.placeholder@test.tw"], ["0900000000"])
    assert n.normalize_email("internal.placeholder@test.tw") is None
    assert n.normalize_phone("0900-000-000") is None
    assert n.extract_phones("電話：0900000000") == []


def test_city_and_legacy_names():
    assert n.city_of("台北市中山區民安里") == "臺北市"
    assert n.city_of("臺北縣板橋市文化路") == "新北市"
    assert n.city_of("104臺北市中山區") == "臺北市"
    assert len(n.CITIES) == 22


def test_extract_only_labelled_phones():
    text = "統編 12184931 傳真：02-1111-2222 電話：02-2698-1222"
    assert n.extract_phones(text) == ["0226981222"]


def test_postal_lookup(env):
    postal.import_csv(write_postal(env["tmp"] / "zip.csv"))
    assert postal.lookup("臺北市中正區測試路一段15號") == ("100001", "6碼")
    assert postal.lookup("臺北市中正區測試路一段16號3樓") == ("100002", "6碼")
    assert postal.lookup("新北市板橋區示範街1號") == ("220001", "6碼")
    assert postal.lookup("基隆市仁愛區樣本路99號") == ("200", "3碼")     # outside 100號以上 -> only 3 digits
    assert postal.lookup("基隆市仁愛區樣本路120號") == ("200001", "6碼")
    assert postal.lookup("火星市某區") == (None, "無")


def test_scope_parser():
    p = {"lane": None, "alley": None, "no": (51, 0)}
    assert postal.scope_match("單  51號至  89號", p)
    assert not postal.scope_match("雙  50號至  88號", p)
    assert postal.scope_match("連  50號以上", p)
    assert not postal.scope_match("連  50號以下", p)
    assert postal.scope_match("  51號", p)
    assert postal.scope_match("連  51號以下含附號", {"lane": None, "alley": None, "no": (51, 2)})
