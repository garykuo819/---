from app import normalize as n
from app.sources import postal
from tests.conftest import write_postal


def test_ubn_checksum_and_leading_zero():
    assert n.valid_ubn("22099131")          # well-known valid number
    assert not n.valid_ubn("22099132")
    assert n.normalize_ubn("1000003") == "01000003"     # spreadsheet lost the leading zero
    assert n.normalize_ubn("01000003.0") == "01000003"
    assert n.normalize_ubn("12345678") is None or n.valid_ubn("12345678")


def test_phone_rules():
    assert n.normalize_phone("(02) 2345-6789") == "0223456789"
    assert n.normalize_phone("+886-2-2345-6789") == "0223456789"
    assert n.normalize_phone("02-2345-6789 #123") == "0223456789"
    assert n.normalize_phone("0912-345-678") == "0912345678"
    assert n.normalize_phone("2345-6789") is None        # no area code -> not guessed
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
    assert n.city_of("新竹科學園區新竹市力行六路8號") == "新竹市"   # real GCIS format
    assert len(n.CITIES) == 22


def test_extract_only_labelled_phones():
    text = "統編 10000102 傳真：02-1111-2222 電話：02-2345-6789"
    assert n.extract_phones(text) == ["0223456789"]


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


def test_official_zip3_file_parses_all_districts(env):
    from pathlib import Path
    from collections import Counter
    raw = (Path(__file__).parent / "fixtures" / "post_zip3_1031225_big5.txt").read_bytes().decode("big5", "replace")
    rows = postal.parse_zip3_text(raw)
    c = Counter(r[0] for r in rows)
    assert len(rows) == 366
    assert c["臺中市"] == 29 and c["屏東縣"] == 33 and c["嘉義縣"] == 18 and c["高雄市"] == 38
    postal.import_zip3_text(raw)
    assert postal.lookup("新北市汐止區新臺五路1段77號8樓之6") == ("221", "3碼")
    assert postal.lookup("新竹市東區光復路2段101號") == ("300", "3碼")
    assert postal.lookup("南投縣中寮鄉中寮村００７鄰鄉林巷４３―１號一樓") == ("541", "3碼")


def test_address_dash_and_neighbourhood():
    assert n.normalize_address("南投縣中寮鄉中寮村００７鄰鄉林巷４３―１號") == "南投縣中寮鄉中寮村7鄰鄉林巷43之1號"
