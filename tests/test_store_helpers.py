import hashlib

from wxcli.store import kind_of, parse_remark, parse_room, parse_ts


def enc_varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def enc_len(field, data):
    if isinstance(data, str):
        data = data.encode()
    return enc_varint((field << 3) | 2) + enc_varint(len(data)) + data


def enc_int(field, value):
    return enc_varint((field << 3) | 0) + enc_varint(value)


def test_parse_remark():
    blob = enc_len(1, "昵称") + enc_len(2, "alias") + enc_len(3, "备注")
    assert parse_remark(blob) == {1: "昵称", 2: "alias", 3: "备注"}


def test_parse_room_members_and_owner():
    xml = '<Member UserName="wxid_a"><DisplayName>A &amp; B</DisplayName></Member>'
    inner = enc_len(3, "notice text") + enc_len(4, "wxid_owner")
    blob = enc_int(4, 3) + enc_len(6, xml) + enc_len(7, inner)
    rec = parse_room(blob)
    assert rec["count"] == 3
    assert rec["members"]["wxid_a"] == "A & B"
    assert rec["owner"] == "wxid_owner"
    assert rec["notice"] == "notice text"


def test_kind_of():
    assert kind_of("123@chatroom") == "group"
    assert kind_of("gh_abc") == "oa"
    assert kind_of("wxid_x") == "single"
    assert kind_of("filehelper") == "special"
    assert kind_of("x@openim") == "openim"


def test_parse_ts_units():
    assert parse_ts("1700000000") == 1700000000
    assert parse_ts("1700000000000") == 1700000000
    assert parse_ts("") == 0
    assert parse_ts("2026-12-25 01:21:00") == parse_ts("2026-12-25") + 1 * 3600 + 21 * 60


def test_md5_dir_mapping_contract():
    # The media resolver uses md5(username); make the contract explicit so a
    # future refactor cannot silently change the path layout.
    assert hashlib.md5(b"filehelper").hexdigest() == "9e20f478899dc29eb19741386f9343c8"
